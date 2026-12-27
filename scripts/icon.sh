#!/bin/sh
# Authoring only. Use Node with @resvg/resvg-js@2.6.2 on NODE_PATH.
# Run scripts/icon.sh --check to compare every rendition without writing files.
set -eu
cd "$(dirname "$0")/.."
case "${1:-}" in
    ""|--check) ;;
    *) echo "Usage: scripts/icon.sh [--check]" >&2; exit 2 ;;
esac
node - "${1:-}" <<'JS'
const fs = require('node:fs');
const { Resvg } = require('@resvg/resvg-js');
const check = process.argv[2] === '--check';
const svg = fs.readFileSync('scripts/HeyBox.svg', 'utf8').trim();
const page = 'heybox/index.html';
const html = fs.readFileSync(page, 'utf8');
const mark = /^    <svg class="mark" [^>]*>[\s\S]*?<\/svg>/gm;
if ((html.match(mark) || []).length !== 1) throw Error('Expected one HeyBox header mark');
const inline = svg.replace('<svg ', '<svg class="mark" aria-hidden="true" ')
                  .replace(/^/gm, '    ');
function update(file, bytes) {
  if (fs.existsSync(file) && fs.readFileSync(file).equals(bytes)) return;
  if (check) throw Error('Run scripts/icon.sh to update ' + file);
  fs.writeFileSync(file, bytes);
}
for (const width of [64, 256]) {
  const image = new Resvg(svg, { fitTo: { mode: 'width', value: width } }).render().asPng();
  update(width === 64 ? 'fnos/ICON.PNG' : 'fnos/ICON_256.PNG', image);
  update('fnos/app/ui/images/icon_' + width + '.png', image);
}
update(page, Buffer.from(html.replace(mark, () => inline)));
JS
