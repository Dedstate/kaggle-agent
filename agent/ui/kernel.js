function classicKernel(manager) {
  return {
    createComm(target) {
      let channel;
      return {
        open(info) {
          channel = manager.new_comm(target, info);
          channel.on_msg((msg) => this.onMsg(msg));
          channel.on_close?.((msg) => this.onClose(msg));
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

function* notebooks(shell) {
  if (!shell) return;
  try {
    yield shell.currentWidget;
  } catch {
    // The active widget may already be disposed.
  }
  const widgets = shell.widgets?.("main");
  if (widgets?.[Symbol.iterator]) yield* widgets;
  else if (widgets?.next) {
    // Older Lumino iterators return the widget itself.
    for (let w = widgets.next(); w && !w.done; w = widgets.next()) yield w.value ?? w;
  }
}

export function findLiveKernel(anchor) {
  let candidate;
  for (const widget of notebooks(window.jupyterapp?.shell)) {
    try {
      const kernel = widget?.sessionContext?.session?.kernel;
      if (!kernel?.createComm || kernel.isDisposed) continue;
      if (widget.node?.contains(anchor)) return { kernel, via: "output" };
      candidate ??= { kernel, via: "shell" };
    } catch {
      // Ignore disposed widgets.
    }
  }
  if (candidate) return candidate;
  const manager = window.Jupyter?.notebook?.kernel?.comm_manager;
  return manager?.new_comm ? { kernel: classicKernel(manager), via: "classic" } : {};
}

export function watchConnection(kernel, disconnected) {
  const change = (_, state) => {
    if (["disconnected", "dead", "restarting", "autorestarting"].includes(state)) disconnected();
  };
  const signals = [kernel.connectionStatusChanged, kernel.statusChanged];
  for (const signal of signals) signal?.connect(change);
  return () => {
    for (const signal of signals) signal?.disconnect(change);
  };
}
