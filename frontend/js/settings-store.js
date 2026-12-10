// Setările panoului (termostat, confort, vreme) — citite o dată și salvate integral prin PUT.
import { api } from './api.js';
import { setTimezone } from './ui.js';

export const homeSettings = {
  data: null,
  _loading: null,
  _queue: Promise.resolve(),

  async load(force = false) {
    if (this.data && !force) return this.data;
    if (!this._loading) {
      this._loading = api.get('/api/home/settings').then((d) => {
        this.data = d;
        setTimezone(d.timezone);
        return d;
      }).finally(() => { this._loading = null; });
    }
    return this._loading;
  },

  /** Aplică mutator(copie) și salvează; salvările sunt serializate ca să nu se suprapună. */
  save(mutator) {
    const run = async () => {
      const base = structuredClone(await this.load());
      mutator(base);
      try {
        this.data = await api.put('/api/home/settings', base);
      } catch (e) {
        await this.load(true);
        throw e;
      }
      setTimezone(this.data.timezone);
      return this.data;
    };
    this._queue = this._queue.then(run, run);
    return this._queue;
  },
};
