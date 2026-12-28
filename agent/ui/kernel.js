function classicKernel(manager) {
  return {
    createComm(target) {
      let channel;
      return {
        open(info) {
          channel = manager.new_comm(target, info);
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
  };
}

function widgetKernel(widget) {
  const kernel = widget?.sessionContext?.session?.kernel;
  return typeof kernel?.createComm === "function" ? kernel : null;
}

function findLiveKernel() {
  const app = window.jupyterapp;
  if (!app) {
    const manager = window.Jupyter?.notebook?.kernel?.comm_manager;
    if (manager?.new_comm) return { kernel: classicKernel(manager), via: "classic" };
    return { kernel: null, via: "no_jupyterapp" };
  }

  try {
    const kernel = widgetKernel(app.shell?.currentWidget);
    if (kernel) return { kernel, via: "shell.currentWidget" };
  } catch {
    // A closing widget may no longer expose a session. Try the other notebooks.
  }

  try {
    const widgets = app.shell?.widgets?.("main");
    if (typeof widgets?.[Symbol.iterator] === "function") {
      for (const widget of widgets) {
        const kernel = widgetKernel(widget);
        if (kernel) return { kernel, via: "shell.widgets(for-of)" };
      }
    } else if (typeof widgets?.next === "function") {
      // Older Lumino iterators return widgets directly, without { value, done }.
      for (let widget = widgets.next(); widget; widget = widgets.next()) {
        const kernel = widgetKernel(widget);
        if (kernel) return { kernel, via: "shell.widgets(lumino)" };
      }
    }
  } catch {
    // Jupyter can dispose the shell while this output is being mounted.
  }
  return { kernel: null, via: "not_found_in_jupyterapp" };
}
