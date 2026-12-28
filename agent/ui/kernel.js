function findLiveKernel() {
  const app = window.jupyterapp;
  const classic = window.Jupyter?.notebook?.kernel?.comm_manager;
  if (!app && classic?.new_comm) {
    return {
      via: "classic",
      kernel: {
        createComm(target) {
          let channel;
          return {
            open(info) {
              channel = classic.new_comm(target, info);
              channel.on_msg((msg) => this.onMsg(msg));
            },
            send(data) {
              channel.send(data);
            },
            close() {
              channel?.close();
            },
          };
        },
      },
    };
  }
  if (!app) return { kernel: null, via: "no_jupyterapp" };
  try {
    const cur = app.shell && app.shell.currentWidget;
    const k1 = cur && cur.sessionContext && cur.sessionContext.session && cur.sessionContext.session.kernel;
    if (k1 && typeof k1.createComm === "function") {
      return { kernel: k1, via: "shell.currentWidget" };
    }
  } catch (_) {}
  try {
    if (app.shell && typeof app.shell.widgets === "function") {
      const iter = app.shell.widgets("main");
      if (iter) {
        if (typeof iter[Symbol.iterator] === "function") {
          for (const w of iter) {
            const k = w && w.sessionContext && w.sessionContext.session && w.sessionContext.session.kernel;
            if (k && typeof k.createComm === "function") {
              return { kernel: k, via: "shell.widgets(for-of)" };
            }
          }
        } else if (typeof iter.next === "function") {
          let w;
          while ((w = iter.next())) {
            const k = w && w.sessionContext && w.sessionContext.session && w.sessionContext.session.kernel;
            if (k && typeof k.createComm === "function") {
              return { kernel: k, via: "shell.widgets(lumino)" };
            }
          }
        }
      }
    }
  } catch (_) {}
  return { kernel: null, via: "not_found_in_jupyterapp" };
}
