"""Offline checks; no Kaggle/GPU/network or actual Pi execution."""
import ast, hashlib, html, io, json, os, re, stat, tempfile, unittest, uuid, zipfile, queue, threading, time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

ROOT=Path(__file__).resolve().parents[1]

def code_cells(filename):
    n=json.loads((ROOT/'notebooks'/filename).read_text())
    return [''.join(c['source']) for c in n['cells'] if c['cell_type']=='code']


def definitions(source, names):
    tree=ast.parse(source)
    selected=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    return compile(ast.Module(body=selected,type_ignores=[]),'offline_defs','exec')


class NotebookTests(unittest.TestCase):
    def test_cells_compile(self):
        files=sorted((ROOT/'notebooks').glob('*.ipynb'));self.assertEqual(len(files),4)
        for p in files:
            n=json.loads(p.read_text());self.assertEqual(n['nbformat'],4)
            self.assertEqual(len({c['id'] for c in n['cells']}),len(n['cells']))
            for i,c in enumerate(n['cells']):
                if c['cell_type']=='code':
                    compile(''.join(c['source']),f'{p.name}:{i}','exec')
                    self.assertEqual(c['outputs'],[])

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.state=self.root/'state';self.exports=self.root/'exports'
        self.session=self.state/'sessions';self.uploads=self.state/'uploads'
        for p in (self.session,self.uploads,self.exports):p.mkdir(parents=True)
        code=code_cells('04_chat_ui.ipynb');backend=next(s for s in code if s.startswith('# 8. B3:'));ui=next(s for s in code if s.startswith('# 9. B3'))
        self.g=dict(globals(),B3_STATE=self.state,B3_SESSIONS=self.session,B3_UPLOADS=self.uploads,B3_EXPORTS=self.exports,
                    B3_FORMAT='kaggle-agent-state-v1',B3_MAX_ARCHIVE=64*1024**2,B3_MAX_ATTACHMENT=128*1024,B3_MAX_FILES=512,
                    B3_TEXT_EXT={'.txt','.md','.csv','.json','.log'})
        names={'b3_sha','b3_text','b3_visible_messages','b3_safe_rel','b3_check_session','b3_validate_payload','b3_target',
               'b3_make_snapshot','b3_restore_snapshot','b3_list_sessions','b3_save_attachment'}
        exec(definitions(backend,names),self.g);exec(definitions(ui,{'b3_safe_html','b3_bubble'}),self.g)
        self.session_file=self.session/'session.jsonl'
        self.session_file.write_text(json.dumps({'type':'session','id':'test-session','version':3})+'\n'+json.dumps({'type':'message','message':{'role':'user','content':'hello test'}})+'\n')
        self.attachment=self.g['b3_save_attachment']({'name':'test.txt','content':memoryview(b'local test')})

    def test_snapshot_roundtrip(self):
        p=self.g['b3_make_snapshot']();target=self.root/'restored'
        self.assertEqual(self.g['b3_restore_snapshot'](p,target),2)
        self.assertEqual((target/'sessions/session.jsonl').read_bytes(),self.session_file.read_bytes())
        self.assertEqual((target/'uploads'/self.attachment.name).read_bytes(),b'local test')
        self.assertEqual(self.g['b3_restore_snapshot'](p,target),2) # idempotent on identical files
        self.assertEqual(self.g['b3_list_sessions'](target/'sessions')[0]['title'],'hello test')

    def test_conflict_no_overwrite(self):
        p=self.g['b3_make_snapshot']();other=self.root/'other';(other/'sessions').mkdir(parents=True)
        f=other/'sessions/session.jsonl';f.write_text('existing chat')
        with self.assertRaises(FileExistsError):self.g['b3_restore_snapshot'](p,other)
        self.assertEqual(f.read_text(),'existing chat');self.assertFalse((other/'uploads').exists())

    def test_zip_traversal_and_tamper(self):
        p=self.g['b3_make_snapshot']();bad=self.root/'bad.zip'
        with zipfile.ZipFile(p) as src,zipfile.ZipFile(bad,'w') as dst:
            for name in src.namelist():
                dst.writestr(name,b'tampered' if name.startswith('uploads/') else src.read(name))
        with self.assertRaises(ValueError):self.g['b3_restore_snapshot'](bad,self.root/'tampered')
        self.assertFalse((self.root/'tampered').exists())
        dangerous='../outside.txt';data=b'x';bad2=self.root/'unsafe.zip'
        manifest={'format':'kaggle-agent-state-v1','pi_version':'1.12.0','files':{dangerous:{'size':1,'sha256':hashlib.sha256(data).hexdigest()}}}
        with zipfile.ZipFile(bad2,'w') as z:z.writestr('manifest.json',json.dumps(manifest));z.writestr(dangerous,data)
        with self.assertRaises(ValueError):self.g['b3_restore_snapshot'](bad2,self.root/'unsafe')
        self.assertFalse((self.root/'outside.txt').exists())

    def test_render_and_visible_history(self):
        message='<script>alert(1)</script> ```<img src=x onerror=alert(1)>```'
        rendered=self.g['b3_bubble']('assistant',message)
        self.assertNotIn('<script>',rendered);self.assertNotIn('<img',rendered);self.assertIn('&lt;script&gt;',rendered)
        msgs=[{'role':'assistant','content':[{'type':'thinking','thinking':'secret'},{'type':'text','text':'visible'}]},{'role':'toolResult','content':'tool output'}]
        self.assertEqual(self.g['b3_visible_messages'](msgs),[('assistant','visible')])

    def test_attachment_limits(self):
        with self.assertRaises(ValueError):self.g['b3_save_attachment']({'name':'bad.exe','content':b'x'})
        with self.assertRaises(ValueError):self.g['b3_save_attachment']({'name':'big.txt','content':b'x'*(128*1024+1)})
        with self.assertRaises(UnicodeDecodeError):self.g['b3_save_attachment']({'name':'bad.txt','content':b'\xff'})

    def test_stop_polling(self):
        # Fake base transport: exercise B3 cancellation while waiting for a record.
        class FakeRPC:
            def __init__(self,session_file=None):self.events=queue.Queue();self.closed=False
            def _next(self,deadline):return self.events.get(timeout=deadline-time.monotonic())
            def prompt(self,message,timeout=600,on_text=None):
                try:return self._next(time.monotonic()+timeout)
                except BaseException:self.closed=True;raise
        backend=next(s for s in code_cells('04_chat_ui.ipynb') if s.startswith('# 8. B3:'))
        tree=ast.parse(backend);classes=[n for n in tree.body if isinstance(n,ast.ClassDef) and n.name in ('ChatStopped','ChatPiRPC')]
        env=dict(globals(),PiRPC=FakeRPC);exec(compile(ast.Module(body=classes,type_ignores=[]),'cancel','exec'),env)
        client=env['ChatPiRPC']();caught=[]
        def work():
            try:client.prompt('hello',timeout=5)
            except BaseException as e:caught.append(e)
        t=threading.Thread(target=work);t.start();client.request_stop();t.join(1)
        self.assertFalse(t.is_alive());self.assertIsInstance(caught[0],env['ChatStopped']);self.assertTrue(client.closed)

if __name__=='__main__':unittest.main()
