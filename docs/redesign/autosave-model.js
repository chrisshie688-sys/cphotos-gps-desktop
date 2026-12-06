'use strict';
// Simulation ONLY: no filesystem writes. Production needs a native SQLite journal.
(function (root) {
  const clone = value => JSON.parse(JSON.stringify(value));
  class AutosaveModel {
    constructor(storage, key = 'cphotos-gps-design-autosave-v1') {
      this.storage = storage;
      this.key = key;
      const saved = storage.getItem(key);
      this.data = saved ? JSON.parse(saved) : {
        version: 1, revision: 0, pending: {}, flight: null,
        written: {}, completed: 0, offline: false
      };
      if (this.data.version !== 1 || !this.data.pending || !this.data.written ||
          !Number.isInteger(this.data.revision) || !Number.isInteger(this.data.completed)) {
        throw new Error('Unsupported saved simulation');
      }
    }
    commit(change) {
      const next = clone(this.data);
      change(next);
      // Publish UI state only AFTER persistence succeeds. Failure keeps prior state.
      this.storage.setItem(this.key, JSON.stringify(next));
      this.data = next;
    }
    submit(entries) {
      this.commit(data => {
        for (const [id, location] of entries) {
          const previous = data.pending[id] || data.written[id];
          if (previous && JSON.stringify(previous.location) === JSON.stringify(location)) continue;
          data.pending[id] = { revision: ++data.revision, location: clone(location) };
        }
      });
    }
    setOffline(value) { this.commit(data => { data.offline = value; }); }
    location(id, original) {
      return this.data.pending[id]?.location || this.data.written[id]?.location || original;
    }
    remaining() {
      return new Set([...Object.keys(this.data.pending), ...(this.data.flight ? [this.data.flight.id] : [])]).size;
    }
    step() {
      if (this.data.offline || !this.remaining()) return false;
      this.commit(data => {
        if (!data.flight) {
          const [id, request] = Object.entries(data.pending)[0];
          data.flight = {id, ...clone(request), phase: 'writing'};
        } else if (data.flight.phase === 'writing') {
          data.flight.phase = 'verifying';
        } else {
          const item = data.flight;
          data.written[item.id] = {revision: item.revision, location: item.location};
          if (data.pending[item.id]?.revision === item.revision) delete data.pending[item.id];
          data.completed++;
          data.flight = null;
        }
      });
      return true;
    }
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = AutosaveModel;
  else root.AutosaveModel = AutosaveModel;
})(globalThis);
