// Bundle the Remotion project once, then render every job in a jobs file.
// Usage: node pipeline/render.mjs <jobs.json>
//   jobs.json = {"jobs": [{"props": {...AdProps}, "out": "/abs/path.mp4"}, ...]}
// Prints one JSON line per event so the Python orchestrator can follow along.
import {bundle} from '@remotion/bundler';
import {renderMedia, selectComposition} from '@remotion/renderer';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const {jobs} = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const log = (o) => process.stdout.write(JSON.stringify(o) + '\n');

const t0 = Date.now();
const serveUrl = await bundle({
	entryPoint: path.join(root, 'src/index.ts'),
	publicDir: path.join(root, 'public'),
});
log({event: 'bundled', ms: Date.now() - t0});

const concurrency = Math.max(2, Math.floor(os.cpus().length * 0.75));
const failed = [];
for (const [i, job] of jobs.entries()) {
	const t = Date.now();
	// 16:9 decodes the footage twice (blurred backdrop + panel): give it fewer workers.
	const workers = job.props.format === '16x9' ? Math.max(2, Math.floor(concurrency / 2)) : concurrency;
	let ok = false;
	for (let attempt = 1; attempt <= 3 && !ok; attempt++) {
		try {
			const composition = await selectComposition({serveUrl, id: 'Ad', inputProps: job.props});
			fs.mkdirSync(path.dirname(job.out), {recursive: true});
			let last = -1;
			await renderMedia({
				serveUrl,
				composition,
				inputProps: job.props,
				codec: 'h264',
				crf: 18,
				pixelFormat: 'yuv420p',
				audioCodec: 'aac',
				audioBitrate: '192k',
				concurrency: attempt === 1 ? workers : Math.max(1, Math.floor(workers / 2)),
				timeoutInMilliseconds: 120000,
				outputLocation: job.out,
				onProgress: ({progress}) => {
					const p = Math.floor(progress * 10);
					if (p !== last) {
						last = p;
						log({event: 'progress', job: i, pct: p * 10});
					}
				},
			});
			ok = true;
		} catch (e) {
			log({event: 'retry', job: i, attempt, error: String(e.message || e).slice(0, 300)});
		}
	}
	if (ok) log({event: 'rendered', job: i, out: job.out, ms: Date.now() - t});
	else {
		failed.push(i);
		log({event: 'failed', job: i});
	}
}
log({event: 'done', ms: Date.now() - t0, failed});
process.exit(failed.length ? 2 : 0);
