// Export one rendered ad as an editable OpenTimelineIO timeline for Premiere / Resolve.
// Usage: node pipeline/export-otio.mjs <name.props.json> [outDir]
//
// Renders the ad as separate layers through the `layer` prop (see schema.ts) and lays
// them out on tracks, all starting at 0 and running the whole ad:
//   V1 base     ProRes 422     footage, grade, motion graphics, grain, end-card backdrop
//   V2 overlay  ProRes 4444    hook, captions, cards, offer, logo bug, end-card copy (alpha)
//   A1 music    WAV            bed with its ducking + fades baked in
//   A2 sfx      WAV            one-shots at their scheduled volumes
//   A3 vo       WAV            voice-over, if the ad has one
// Stems are the pre-master mix: lotus_ads.py's −14 LUFS gain + peak limiter run on the
// finished MP4, so they are not in the stems (the gain is written to the .otio metadata).
import {bundle} from '@remotion/bundler';
import {renderMedia, selectComposition} from '@remotion/renderer';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const propsPath = path.resolve(process.argv[2] ?? '');
if (!process.argv[2] || !fs.existsSync(propsPath)) {
	console.error('usage: node pipeline/export-otio.mjs <name.props.json> [outDir]');
	process.exit(1);
}
const props = JSON.parse(fs.readFileSync(propsPath, 'utf8'));
const name = path.basename(propsPath).replace(/\.props\.json$/, '');
const outDir = path.resolve(process.argv[3] ?? path.join(path.dirname(propsPath), '..', 'otio', name));
fs.mkdirSync(outDir, {recursive: true});
const log = (o) => process.stdout.write(JSON.stringify(o) + '\n');

const layers = [
	{layer: 'base', kind: 'Video', track: 'V1 base', file: `${name}_base.mov`, opts: {codec: 'prores', proResProfile: 'standard', pixelFormat: 'yuv422p10le', imageFormat: 'png', muted: true}},
	{layer: 'overlay', kind: 'Video', track: 'V2 overlay', file: `${name}_overlay.mov`, opts: {codec: 'prores', proResProfile: '4444', pixelFormat: 'yuva444p10le', imageFormat: 'png', muted: true}},
	...(props.audio?.music ? [{layer: 'music', kind: 'Audio', track: 'A1 music', file: `${name}_music.wav`, opts: {codec: 'wav'}}] : []),
	...(props.audio?.sfx?.length ? [{layer: 'sfx', kind: 'Audio', track: 'A2 sfx', file: `${name}_sfx.wav`, opts: {codec: 'wav'}}] : []),
	...(props.audio?.vo ? [{layer: 'vo', kind: 'Audio', track: 'A3 vo', file: `${name}_vo.wav`, opts: {codec: 'wav'}}] : []),
];

const t0 = Date.now();
const serveUrl = await bundle({entryPoint: path.join(root, 'src/index.ts'), publicDir: path.join(root, 'public')});
log({event: 'bundled', ms: Date.now() - t0});

let fps = 30;
let frames = 0;
for (const L of layers) {
	const inputProps = {...props, layer: L.layer};
	const composition = await selectComposition({serveUrl, id: 'Ad', inputProps});
	fps = composition.fps;
	frames = composition.durationInFrames;
	const out = path.join(outDir, L.file);
	const t = Date.now();
	await renderMedia({serveUrl, composition, inputProps, outputLocation: out, overwrite: true, timeoutInMilliseconds: 120000, ...L.opts});
	log({event: 'rendered', layer: L.layer, out, ms: Date.now() - t});
}

// Probe every file: never trust the intended duration.
const probe = (file) => {
	const out = execFileSync('npx', ['remotion', 'ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_name,pix_fmt,sample_rate,sample_fmt', '-of', 'json', file], {cwd: root, encoding: 'utf8'});
	return JSON.parse(out);
};
const rt = (value) => ({OTIO_SCHEMA: 'RationalTime.1', value, rate: fps});
const range = (start, dur) => ({OTIO_SCHEMA: 'TimeRange.1', start_time: rt(start), duration: rt(dur)});

const tracks = [];
const report = [];
for (const L of layers) {
	const file = path.join(outDir, L.file);
	const st = fs.statSync(file);
	if (!st.size) throw new Error(`empty render: ${file}`);
	const p = probe(file);
	const avail = Math.round(Number(p.format.duration) * fps);
	if (avail < frames) throw new Error(`${L.file} is ${avail} frames, the ad needs ${frames}`);
	report.push({file: L.file, frames: avail, streams: p.streams});
	tracks.push({
		OTIO_SCHEMA: 'Track.1',
		name: L.track,
		kind: L.kind,
		children: [
			{
				OTIO_SCHEMA: 'Clip.1',
				name: L.file,
				source_range: range(0, frames),
				media_reference: {OTIO_SCHEMA: 'ExternalReference.1', target_url: pathToFileURL(file).href, available_range: range(0, avail)},
				metadata: {lotus_ads: {layer: L.layer}},
			},
		],
	});
}

// Master gain lotus_ads.py applied to the finished MP4, if its manifest is next door.
let master = null;
try {
	const man = JSON.parse(fs.readFileSync(path.join(path.dirname(propsPath), '..', 'manifest.json'), 'utf8'));
	master = (man.ads ?? []).find((a) => a.name === name)?.loudness ?? null;
} catch {}

const timeline = {
	OTIO_SCHEMA: 'Timeline.1',
	name,
	global_start_time: rt(0),
	metadata: {lotus_ads: {format: props.format, template: props.template, master_loudness: master, note: 'Stems are pre-master; apply master gain_db (or master to -14 LUFS) in the editor.'}},
	tracks: {OTIO_SCHEMA: 'Stack.1', name, children: tracks}, // Premiere names the sequence after the stack
};
const otioPath = path.join(outDir, `${name}.otio`);
fs.writeFileSync(otioPath, JSON.stringify(timeline, null, 2));
JSON.parse(fs.readFileSync(otioPath, 'utf8'));
log({event: 'done', otio: otioPath, fps, frames, files: report, ms: Date.now() - t0});
