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

/** Preferințe de afișare ale acestui ecran (salvate local, nu pe hub). */
export const display = {
  /** Efecte reduse: sticlă mată fără blur, mult mai ușoară pentru GPU-ul Raspberry Pi. */
  get lowfx() { return localStorage.getItem('edgeguard.lowfx') === '1'; },
  set lowfx(on) {
    localStorage.setItem('edgeguard.lowfx', on ? '1' : '0');
    this.apply();
  },
  /** Tema: „auto" (zi între răsărit și apus), „day" sau „night". */
  get theme() {
    const t = localStorage.getItem('edgeguard.theme');
    return THEMES.includes(t) ? t : 'auto';
  },
  set theme(t) {
    localStorage.setItem('edgeguard.theme', THEMES.includes(t) ? t : 'auto');
    this.apply();
  },
  /** Tema efectivă acum: „day" sau „night". */
  get resolvedTheme() {
    if (this.theme !== 'auto') return this.theme;
    return isDaytime(sunInfo) ? 'day' : 'night';
  },
  /** Primește starea live a hub-ului (pentru răsărit/apus) și reaplică tema dacă s-a schimbat. */
  updateSun(state) {
    const d0 = state?.home?.weather?.daily?.[0];
    sunInfo = { sunrise: d0?.sunrise, sunset: d0?.sunset, tz: state?.home?.timezone };
    this.apply();
  },
  apply() {
    document.getElementById('stage')?.classList.toggle('lowfx', this.lowfx);
    const root = document.documentElement;
    const t = this.resolvedTheme;
    if (root.dataset.theme !== t) root.dataset.theme = t;
    root.dataset.themeMode = this.theme;
  },
};

const THEMES = ['auto', 'day', 'night'];
let sunInfo = null;

/** Zi = între răsărit și apus (din prognoza meteo, ora locală a casei); fără prognoză: 07:00–20:00. */
function isDaytime(sun) {
  const toMin = (iso) => +iso.slice(11, 13) * 60 + +iso.slice(14, 16);
  // Ora casei (fusul orar din setări), nu neapărat a browserului
  let now;
  try {
    const [h, m] = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: sun?.tz || undefined })
      .format(new Date()).split(':').map(Number);
    now = h * 60 + m;
  } catch {
    const d = new Date();
    now = d.getHours() * 60 + d.getMinutes();
  }
  if (sun?.sunrise && sun?.sunset) return now >= toMin(sun.sunrise) && now < toMin(sun.sunset);
  return now >= 7 * 60 && now < 20 * 60;
}

// Reevaluăm tema automată în fiecare minut (trecerea zi ↔ noapte fără reîncărcare).
setInterval(() => display.apply(), 60_000);
