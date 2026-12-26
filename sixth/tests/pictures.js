// Draws a set of test texts as screenshots, in changing fonts, sizes and colours.
//   node tests/pictures.js bench/texts/last.jsonl FOLDER [font.woff2 ...]
// With font files, those are used in place of this computer's fonts.
// Then: go run ./cmd/textcheck -pictures FOLDER bench/texts/last.jsonl
const { chromium } = require('playwright'); const fs = require('fs'); const path = require('path');
const [, , file, out, ...fonts] = process.argv;
const faces = fonts.map((f, i) => `@font-face{font-family:f${i};src:url(data:font/woff2;base64,${fs.readFileSync(f).toString('base64')})}`).join('');
const looks = [
  'font:16px "Liberation Sans";background:#fff;color:#222', 'font:14px "DejaVu Sans Mono";background:#1c1f26;color:#d8dee9', 'font:20px "Liberation Serif";background:#fdf6e3;color:#333',
  'font:13px Inter;background:#f4f6f8;color:#445', 'font:bold 24px Carlito;background:#0b5a52;color:#fff', 'font:12px "DejaVu Sans";background:#fff;color:#888',
  'font:18px "JetBrains Mono";background:#fff;color:#0a3069', 'font:italic 17px Caladea;background:#fff;color:#111', 'font:16px Inter;background:linear-gradient(20deg,#fde,#cef);color:#213', 'font:15px "Liberation Sans";background:#fff;color:#f2f2f2'];
const safe = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
(async () => {
  fs.mkdirSync(out, { recursive: true });
  const b = await chromium.launch(), p = await b.newPage({ viewport: { width: 820, height: 300 } });
  const rows = fs.readFileSync(file, 'utf8').trim().split('\n').map(JSON.parse);
  for (const [i, r] of rows.entries()) {
    const look = fonts.length ? looks[i % looks.length].replace(/px [^;]+;/, `px f${i % fonts.length};`) : looks[i % looks.length];
    await p.setContent(`<style>${faces}</style><body style="margin:0"><div id="x" style='${look};padding:26px;line-height:1.45;white-space:pre-wrap'>${safe(r.t)}</div>`);
    await p.evaluate(() => document.fonts.ready);
    const e = p.locator('#x'), f = path.join(out, String(i));
    if (i % 4 === 3) await e.screenshot({ path: f + '.jpg', type: 'jpeg', quality: 70 }); else await e.screenshot({ path: f + '.png' });
  }
  await b.close();
})();
