// „Ce medicament țin în mână?": telefonul face o poză cu aplicația lui de cameră (merge și pe HTTP,
// fără certificat), o micșorează și o trimite Pi-ului, care citește codul de bare (OpenCV).

/** Pe ce ecrane are sens butonul: telefoane/tablete cu cameră (nu kiosk-ul din casă). */
export const canScanBarcode = () => matchMedia('(pointer: coarse)').matches && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1';

const MAX_SIDE = 1600;

/**
 * Deschide camera telefonului (trebuie apelat direct dintr-o atingere) și întoarce poza ca JPEG
 * micșorat, sau null dacă persoana a renunțat.
 */
export function takePhoto() {
  return new Promise((resolve) => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'image/*';
    input.capture = 'environment';
    input.style.display = 'none';
    document.body.appendChild(input);
    const done = (v) => { input.remove(); resolve(v); };
    input.addEventListener('cancel', () => done(null));
    input.addEventListener('change', async () => {
      const file = input.files?.[0];
      if (!file) { done(null); return; }
      try { done(await shrink(file)); } catch { done(file); }
    });
    input.click();
  });
}

async function shrink(file) {
  const bmp = await createImageBitmap(file);
  const scale = Math.min(1, MAX_SIDE / Math.max(bmp.width, bmp.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(bmp.width * scale);
  canvas.height = Math.round(bmp.height * scale);
  canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
  bmp.close?.();
  return new Promise((ok) => canvas.toBlob((b) => ok(b || file), 'image/jpeg', 0.88));
}

/** Trimite poza la Pi: { code, found, medication?, due_now?, next_time?, taken_today? }. */
export async function decodePhoto(blob) {
  const res = await fetch('/api/meds/barcode', { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: blob });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.detail || `Eroare ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

/** Poză + citire: întoarce codul de bare sau null (anulat / nu s-a găsit niciun cod). */
export async function scanBarcode() {
  const photo = await takePhoto();
  if (!photo) return null;
  const r = await decodePhoto(photo);
  return r.code || null;
}
