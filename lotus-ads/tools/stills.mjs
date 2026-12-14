// node stills.mjs <outdir> <props.json>... : renders frames at hook / mid scenes / end card
import {bundle} from '@remotion/bundler';
import {renderStill, selectComposition} from '@remotion/renderer';
import fs from 'node:fs'; import path from 'node:path';
const root = process.cwd();
const [out, ...files] = process.argv.slice(2);
const serveUrl = await bundle({entryPoint: path.join(root, 'src/index.ts'), publicDir: path.join(root, 'public')});
for (const f of files) {
  const props = JSON.parse(fs.readFileSync(f, 'utf8'));
  const comp = await selectComposition({serveUrl, id: 'Ad', inputProps: props});
  const fps = props.fps, sc = props.scenes;
  const times = [1.2, sc[1].startSec + 1.7, sc[2].startSec + 1.5, sc[3].startSec + 1.6, props.cta.startSec + 2.4];
  for (const [i, t] of times.entries()) {
    const o = path.join(out, path.basename(f).replace('.props.json', `_${i}.jpg`));
    await renderStill({serveUrl, composition: comp, inputProps: props, frame: Math.round(t * fps), output: o, imageFormat: 'jpeg', jpegQuality: 80});
  }
  console.log('ok', path.basename(f));
}
