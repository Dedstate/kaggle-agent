"""Offline native widget and workbench logic checks. No cloud or LLM requests."""
import asyncio, json, os, tempfile, time, unittest
from pathlib import Path
from datetime import datetime, timezone
try:
    import ipywidgets
    import markdown_it
    import mdit_py_plugins
    DEPENDENCIES=True
except ImportError:
    DEPENDENCIES=False
ROOT=Path(__file__).resolve().parents[1]

@unittest.skipUnless(DEPENDENCIES,'Install ipywidgets, markdown-it-py and mdit-py-plugins for widget checks')
class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name)/'baseline_b3';root.mkdir()
        uploads=root/'state'/'uploads';uploads.mkdir(parents=True);exports=root/'exports';exports.mkdir()
        class ChatStopped(Exception):pass
        class FakeBackend:
            def __init__(self):self.current='a';self.records={'a':[]};self.closed=False;self.aborted=False
            def history(self):return list(self.records[self.current])
            def info(self):return {'sessionId':self.current}
            def new(self):self.current='b';self.records['b']=[];return self.info()
            def open(self,path):self.current=Path(path).stem;return self.info()
            def ask(self,prompt,on_text=None):
                self.records[self.current].append(('user',prompt));on_text('**answer**');self.records[self.current].append(('assistant','**answer**'))
                if self.aborted:raise ChatStopped('aborted')
                return {'text':'**answer**','seconds':1.2,'first_visible_seconds':.4,'usage':{'input':3,'cacheRead':7,'output':2},'tools':[]}
            def snapshot(self):p=exports/'state.zip';p.write_bytes(b'fake');return p
            def stop(self):self.aborted=True
            def close(self):self.closed=True
        backend=FakeBackend();self.backend=backend;self.root=root
        def list_sessions():return [{'id':k,'title':v[0][1],'path':str(root/(k+'.jsonl'))} for k,v in backend.records.items() if v]
        env={'B3_ROOT':root,'B3_EXPORTS':exports,'B3_UPLOADS':uploads,'PI_MODEL':'test-model',
             'B3_BACKEND':backend,'ChatStopped':ChatStopped,'b3_list_sessions':list_sessions,'stop_server':lambda:None}
        nb=json.loads((ROOT/'notebooks/05_model_workbench.ipynb').read_text());source=''.join(nb['cells'][-1]['source']).split('# Replace only the UI')[0]
        exec(compile(source,'workbench_ui','exec'),env);self.env=env;self.ui=env['ModelWorkbench'](backend);self.addCleanup(self.ui.panel.close)

    def test_widget_and_markdown(self):
        self.assertIn('Workbench',self.ui.theme.value)
        render=self.env['wb_render_text']
        out=render('**bold**\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n$x^2$\n\n<script>alert(1)</script> ![x](https://bad.example/x)')
        self.assertIn('<strong>bold</strong>',out);self.assertIn('<table>',out);self.assertIn('x^2',out)
        self.assertNotIn('<script>',out);self.assertNotIn('<img',out);self.assertNotIn('<a href=',out)
        dangerous=self.env['wb_tex'](r'\href{https://bad.example}{x}',{})
        self.assertIn('<code>',dangerous)

    def test_generation_metrics_and_rating(self):
        asyncio.run(self.ui._generate('hello',()))
        self.assertEqual(self.backend.history(),[('user','hello'),('assistant','**answer**')])
        self.assertEqual(self.ui.last_run['metrics']['cache_percent'],70.0)
        self.assertEqual(json.loads((self.root/'B3_status.json').read_text())['status'],'CHAT_COMPLETED')
        self.ui.note.value='fine';self.ui._rate('useful');row=json.loads((self.root/'workbench/reviews.jsonl').read_text());self.assertEqual(row['rating'],'useful');self.assertEqual(row['note'],'fine')
        asyncio.run(self.ui._export_md());self.assertTrue(list((self.root/'exports').glob('*.md')))
        asyncio.run(self.ui._switch(True,None));self.assertEqual(self.ui.history,[])
        asyncio.run(self.ui._switch(False,str(self.root/'a.jsonl')));self.assertEqual(len(self.ui.history),2)

    def test_abort_and_finish(self):
        self.backend.aborted=True;asyncio.run(self.ui._generate('stop',()))
        report=json.loads((self.root/'B3_status.json').read_text());self.assertEqual(report['status'],'CHAT_STOPPED');self.assertTrue(report['history_restored']);self.assertIsNone(self.ui.last_run)
        asyncio.run(self.ui._finish());self.assertTrue(self.ui.finished);self.assertTrue(self.backend.closed)
        self.assertEqual(json.loads((self.root/'B3_status.json').read_text())['status'],'SESSION_FINISHED')

if __name__=='__main__':unittest.main()
