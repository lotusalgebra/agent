import React from 'react';
import {
	AbsoluteFill,
	Audio,
	Easing,
	Img,
	interpolate,
	OffthreadVideo,
	random,
	Sequence,
	spring,
	staticFile,
	useCurrentFrame,
	useVideoConfig,
} from 'remotion';
import type {AdProps} from './schema';
import {layoutFor, paperLayout, type Layout} from './layout';
import {FONTS, GOLD, THEMES, type Theme} from './templates';

type Ctx = {props: AdProps; L: Layout; T: Theme; head: string; body: string};

const src = (p: string) => (p.startsWith('http') ? p : staticFile(p));
const clamp = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;

// "*2h 15m*" can span words: carry the emphasis state across them.
const parseEmphasis = (text: string) => {
	let on = false;
	return text.split(/\s+/).filter(Boolean).map((w) => {
		const opens = w.startsWith('*');
		const closes = w.replace(/[.,!?]+$/, '').endsWith('*');
		const emph = on || opens;
		on = (on || opens) && !closes;
		return {text: w.replace(/\*/g, ''), emph};
	});
};

const goldText: React.CSSProperties = {
	backgroundImage: GOLD,
	backgroundSize: '200% 100%',
	WebkitBackgroundClip: 'text',
	backgroundClip: 'text',
	color: 'transparent',
	WebkitTextFillColor: 'transparent',
};

// ---------- backdrops + particles ----------

const Studio: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {T, props} = c;
	const b = props.brand;
	const spin = frame * 0.25;
	return (
		<AbsoluteFill style={{background: T.studio(b)}}>
			{T.particles === 'sparkle' ? (
				// slow rotating light rays behind the product
				<AbsoluteFill
					style={{
						background: `repeating-conic-gradient(from ${spin}deg at 50% 42%, rgba(255,214,120,.10) 0deg 6deg, transparent 6deg 22deg)`,
						maskImage: 'radial-gradient(60% 45% at 50% 42%, #000 0%, transparent 100%)',
						WebkitMaskImage: 'radial-gradient(60% 45% at 50% 42%, #000 0%, transparent 100%)',
					}}
				/>
			) : null}
			{T.cut === 'slide' ? (
				<AbsoluteFill
					style={{
						background: `repeating-linear-gradient(-45deg, rgba(255,255,255,.05) 0 2px, transparent 2px 40px)`,
						transform: `translateX(${(frame * 1.5) % 56}px)`,
					}}
				/>
			) : null}
		</AbsoluteFill>
	);
};

const Particles: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {width, height, fps} = useVideoConfig();
	const kind = c.T.particles;
	const t = frame / fps;
	if (kind === 'none' || kind === 'confetti') return null;
	const n = {bubbles: 26, sparkle: 22, steam: 6, bokeh: 12}[kind];
	return (
		<AbsoluteFill style={{pointerEvents: 'none', overflow: 'hidden'}}>
			{Array.from({length: n}).map((_, i) => {
				const r = (k: string) => random(`${kind}-${i}-${k}`);
				if (kind === 'bubbles') {
					const size = 6 + r('s') * 22;
					const speed = 0.08 + r('v') * 0.14; // screen heights / s
					const y = (1.1 - ((t * speed + r('y')) % 1.2)) * height;
					const x = r('x') * width + Math.sin(t * 2 + i) * 14;
					return <div key={i} style={{position: 'absolute', left: x, top: y, width: size, height: size, borderRadius: '50%', border: '2px solid rgba(255,255,255,.55)', background: 'radial-gradient(circle at 30% 30%, rgba(255,255,255,.6), rgba(255,255,255,.05) 60%)', opacity: 0.75}} />;
				}
				if (kind === 'sparkle') {
					const period = 1.6 + r('p') * 1.8;
					const ph = ((t + r('o') * period) % period) / period;
					const a = Math.sin(ph * Math.PI) ** 3;
					const size = (18 + r('s') * 34) * (width / 1080);
					return (
						<div key={i} style={{position: 'absolute', left: r('x') * width, top: r('y') * height, width: size, height: size, transform: `translate(-50%,-50%) rotate(${ph * 90}deg) scale(${0.4 + a * 0.8})`, opacity: a}}>
							<div style={{position: 'absolute', left: '50%', top: 0, width: 2, height: '100%', marginLeft: -1, background: 'linear-gradient(180deg, transparent, #fff6c8, transparent)'}} />
							<div style={{position: 'absolute', top: '50%', left: 0, height: 2, width: '100%', marginTop: -1, background: 'linear-gradient(90deg, transparent, #fff6c8, transparent)'}} />
							<div style={{position: 'absolute', left: '50%', top: '50%', width: 8, height: 8, margin: -4, borderRadius: '50%', background: '#fff', boxShadow: '0 0 18px 6px rgba(255,220,140,.8)'}} />
						</div>
					);
				}
				if (kind === 'steam') {
					const life = 4 + r('l') * 2;
					const ph = ((t + r('o') * life) % life) / life;
					const size = width * (0.35 + r('s') * 0.3);
					return <div key={i} style={{position: 'absolute', left: r('x') * width - size / 2 + Math.sin(t + i) * 30, top: height * (0.95 - ph * 0.9) - size / 2, width: size, height: size, borderRadius: '50%', background: 'radial-gradient(circle, rgba(255,240,225,.16) 0%, transparent 65%)', filter: 'blur(18px)', opacity: Math.sin(ph * Math.PI)}} />;
				}
				// bokeh
				const size = width * (0.08 + r('s') * 0.14);
				return <div key={i} style={{position: 'absolute', left: (r('x') * width + t * 18 * (r('d') - 0.5) * 4) % width, top: r('y') * height + Math.sin(t * 0.8 + i) * 24, width: size, height: size, borderRadius: '50%', background: c.props.brand.accent, opacity: 0.12 + r('a') * 0.14, filter: 'blur(14px)'}} />;
			})}
		</AbsoluteFill>
	);
};

const Confetti: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {width, height, fps} = useVideoConfig();
	const t = frame / fps;
	if (t > 2.6) return null;
	const cols = [c.props.brand.accent, '#ffffff', c.props.brand.primary, '#ff5a5f'];
	return (
		<AbsoluteFill style={{pointerEvents: 'none', overflow: 'hidden'}}>
			{Array.from({length: 46}).map((_, i) => {
				const r = (k: string) => random(`cf-${i}-${k}`);
				const x0 = width * (0.5 + (r('x') - 0.5) * 0.3);
				const vx = (r('vx') - 0.5) * width * 1.1;
				const vy = -height * (0.7 + r('vy') * 0.6);
				const g = height * 1.6;
				const x = x0 + vx * t;
				const y = height * 0.55 + vy * t + 0.5 * g * t * t;
				const w = (12 + r('w') * 14) * (width / 1080);
				return <div key={i} style={{position: 'absolute', left: x, top: y, width: w, height: w * 0.45, background: cols[i % cols.length], transform: `rotate(${t * 540 * (r('r') - 0.5)}deg)`, borderRadius: 2, opacity: interpolate(t, [2, 2.6], [1, 0], clamp)}} />;
			})}
		</AbsoluteFill>
	);
};

// ---------- footage ----------

const Shot: React.FC<{c: Ctx; scene: AdProps['scenes'][number]; index: number; durationFrames: number; blurred?: boolean}> = ({c, scene, index, durationFrames, blurred}) => {
	const frame = useCurrentFrame();
	const {width} = useVideoConfig();
	const {T} = c;
	const N = T.cutFrames;
	const first = index === 0;
	const p = first ? 1 : interpolate(frame, [0, N], [0, 1], {...clamp, easing: Easing.out(Easing.cubic)});
	// Each cut style decides how the incoming shot arrives.
	let opacity = p;
	let scaleIn = 1;
	let tx = 0;
	let blurIn = 0;
	if (!first) {
		if (T.cut === 'flash') scaleIn = interpolate(p, [0, 1], [1.14, 1]);
		if (T.cut === 'fade') scaleIn = interpolate(p, [0, 1], [1.05, 1]);
		if (T.cut === 'zoom') {
			scaleIn = interpolate(p, [0, 1], [1.28, 1]);
			blurIn = (1 - p) * 14;
		}
		if (T.cut === 'slide') {
			opacity = 1;
			tx = (1 - p) * width * (index % 2 ? 1 : -1);
			blurIn = (1 - p) * 10;
		}
	}
	const fx = scene.focusX * 100;
	const fy = scene.focusY * 100;
	const drift = interpolate(frame, [0, durationFrames], index % 2 ? [1.1, 1.03] : [1.03, 1.1]);
	// Photos get a real camera move (video already moves on its own).
	const photo = scene.kind === 'image' && scene.fit !== 'contain';
	const MOVES = ['push', 'pan-left', 'rise', 'pan-right', 'pull', 'tilt'] as const;
	const move = scene.motion ?? MOVES[index % MOVES.length];
	const k = interpolate(frame, [0, durationFrames], [0, 1], {...clamp, easing: Easing.inOut(Easing.sin)});
	let cam = `scale(${scaleIn * drift})`;
	if (photo) {
		const z = {push: 1.06 + 0.16 * k, pull: 1.22 - 0.16 * k, 'pan-left': 1.18, 'pan-right': 1.18, rise: 1.16, tilt: 1.14}[move];
		const x = move === 'pan-left' ? 6 - 12 * k : move === 'pan-right' ? -6 + 12 * k : 0;
		const y = move === 'rise' ? 5 - 10 * k : 0;
		const rot = move === 'tilt' ? `perspective(1600px) rotateY(${4 - 8 * k}deg) rotateX(${1.5 - 3 * k}deg)` : '';
		cam = `${rot} translate(${x}%, ${y}%) scale(${scaleIn * z})`;
	}
	const media: React.CSSProperties = {
		width: '100%',
		height: '100%',
		objectFit: 'cover',
		objectPosition: `${fx}% ${fy}%`,
		transform: cam,
		transformOrigin: `${fx}% ${fy}%`,
		filter: blurred ? 'blur(48px) brightness(0.42) saturate(1.2)' : blurIn ? `blur(${blurIn}px)` : undefined,
	};
	const contain = scene.kind === 'image' && scene.fit === 'contain';
	const shake = scene.card?.type === 'agitate' && !blurred ? interpolate(frame, [0, 14], [1, 0], clamp) * 18 : 0;
	return (
		<AbsoluteFill style={{opacity, transform: tx || shake ? `translate(${tx + Math.sin(frame * 2.7) * shake}px, ${Math.cos(frame * 3.1) * shake}px)` : undefined}}>
			{scene.kind === 'video' && scene.src ? <OffthreadVideo src={src(scene.src)} muted style={media} /> : null}
			{scene.kind === 'image' && scene.src && !contain ? <Img src={src(scene.src)} style={media} /> : null}
			{/* photos are brighter than footage: a scrim keeps the copy readable */}
			{photo && !blurred && !c.T.paper ? <AbsoluteFill style={{background: 'radial-gradient(90% 70% at 50% 45%, rgba(0,0,0,.18) 0%, rgba(0,0,0,.42) 100%)'}} /> : null}
			{/* and a soft pool of shade where the hook / stat sits */}
			{photo && !blurred && !c.T.paper ? <AbsoluteFill style={{background: `radial-gradient(75% 17% at ${c.L.align === 'center' ? 50 : 32}% ${c.L.hookY * 100}%, rgba(0,0,0,${c.T.emphasis === 'gold' ? 0.7 : 0.5}) 0%, transparent 100%)`}} /> : null}
			{scene.kind === 'studio' || contain ? <Studio c={c} /> : null}
			{contain && scene.src ? (
				<AbsoluteFill style={{alignItems: 'center', justifyContent: 'center'}}>
					<Img
						src={src(scene.src)}
						style={{
							maxWidth: '74%',
							maxHeight: '52%',
							objectFit: 'contain',
							transform: `translateY(${Math.sin(frame / 18) * 10}px) scale(${scaleIn * (0.96 + 0.04 * drift)})`,
							filter: `drop-shadow(0 40px 50px rgba(0,0,0,.55))${blurIn ? ` blur(${blurIn}px)` : ''}`,
						}}
					/>
				</AbsoluteFill>
			) : null}
			{!first && !blurred && T.cut === 'flash' ? (
				<AbsoluteFill style={{background: '#fff', opacity: interpolate(frame, [0, 2, 6], [0.55, 0.25, 0], clamp)}} />
			) : null}
			{!first && !blurred && T.cut === 'shine' ? (
				// a warm light band sweeping across the cut
				<AbsoluteFill
					style={{
						background: 'linear-gradient(105deg, transparent 35%, rgba(255,236,170,.0) 40%, rgba(255,240,190,.75) 50%, rgba(255,236,170,0) 60%, transparent 65%)',
						transform: `translateX(${interpolate(frame, [0, N + 6], [-100, 100], clamp)}%)`,
						mixBlendMode: 'screen',
					}}
				/>
			) : null}
		</AbsoluteFill>
	);
};

// Motion-graphics accent that plays at the start of every scene (a shape wipe
// over the cut, rings drawing on, a liquid wave...), one style per template.
const Accent: React.FC<{c: Ctx; index: number; dur: number}> = ({c, index, dur}) => {
	const frame = useCurrentFrame();
	const {width, height, fps} = useVideoConfig();
	const {T, props, L} = c;
	const b = props.brand;
	const t = frame / fps;
	const ease = (a: number, z: number) => interpolate(frame, [a, z], [0, 1], {...clamp, easing: Easing.inOut(Easing.cubic)});
	if (T.mg === 'bars') {
		if (index === 0) return null;
		// three skewed brand bars sweep across the cut
		return (
			<AbsoluteFill style={{overflow: 'hidden', pointerEvents: 'none'}}>
				{[b.accent, b.primary, '#ffffff'].map((col, i) => {
					const k = ease(i * 2 - 8, i * 2 + 6);
					return <div key={i} style={{position: 'absolute', top: -height * 0.2, height: height * 1.4, width: width * (0.22 - i * 0.05), left: interpolate(k, [0, 1], [-width * 0.5, width * 1.3]), background: col, transform: 'skewX(-18deg)', opacity: i === 2 ? 0.8 : 1}} />;
				})}
			</AbsoluteFill>
		);
	}
	if (T.mg === 'wave') {
		// liquid wave rises over the cut and drains away
		const up = index === 0 ? 0 : interpolate(frame, [-6, 2, 10], [0, 1, 0], clamp);
		const ph = t * 6;
		const path = (amp: number, off: number) => {
			let d = `M0 ${height}`;
			for (let x = 0; x <= width; x += width / 24) d += ` L${x} ${height * (1 - up * 1.1) + Math.sin(x / width * Math.PI * 3 + ph + off) * amp}`;
			return d + ` L${width} ${height} Z`;
		};
		return (
			<AbsoluteFill style={{pointerEvents: 'none'}}>
				<svg width={width} height={height}>
					<path d={path(height * 0.03, 0)} fill={b.accent} opacity={0.85} />
					<path d={path(height * 0.025, 1.7)} fill={b.primary} opacity={0.9} />
				</svg>
				{/* low wave that keeps rolling along the bottom */}
				<svg width={width} height={height} style={{position: 'absolute', inset: 0, opacity: 0.35}}>
					<path d={(() => { let d = `M0 ${height}`; for (let x = 0; x <= width; x += width / 24) d += ` L${x} ${height * 0.965 + Math.sin(x / width * Math.PI * 2 + ph * 0.6) * height * 0.008}`; return d + ` L${width} ${height} Z`; })()} fill={b.accent} />
				</svg>
			</AbsoluteFill>
		);
	}
	if (T.mg === 'frame') {
		// a thin warm frame draws itself around the shot
		const k = ease(2, 26);
		const inset = Math.min(width, height) * 0.04;
		const w = width - inset * 2;
		const h = height - inset * 2;
		const per = 2 * (w + h);
		return (
			<AbsoluteFill style={{pointerEvents: 'none'}}>
				<svg width={width} height={height}>
					<rect x={inset} y={inset} width={w} height={h} fill="none" stroke={b.accent} strokeWidth={2} strokeDasharray={per} strokeDashoffset={per * (1 - k)} opacity={0.7} />
				</svg>
				{/* warm light leak drifting across */}
				<AbsoluteFill style={{background: `radial-gradient(40% 30% at ${20 + 60 * ((t * 0.12 + index * 0.3) % 1)}% 20%, rgba(255,170,80,.22), transparent 70%)`, mixBlendMode: 'screen'}} />
			</AbsoluteFill>
		);
	}
	if (T.mg === 'rings') {
		// gold rings draw on around the stat line, slowly turning
		const cx = L.panel && props.scenes.every((x) => x.kind === 'studio') ? L.panel.x + L.panel.w / 2 : L.align === 'center' ? width / 2 : L.textColumn.x + L.textColumn.w * 0.3;
		const cy = L.panel && props.scenes.every((x) => x.kind === 'studio') ? L.panel.y + L.panel.h / 2 : L.hookY * height;
		const R = Math.min(width, height) * 0.3;
		const k = ease(0, 30);
		return (
			<AbsoluteFill style={{pointerEvents: 'none', opacity: interpolate(frame, [dur - 10, dur], [1, 0], clamp)}}>
				<svg width={width} height={height}>
					<defs>
						<linearGradient id={`g${index}`} x1="0" x2="1">
							<stop offset="0" stopColor="#8a6a1f" /><stop offset="0.45" stopColor="#fff2b0" /><stop offset="1" stopColor="#b8892c" />
						</linearGradient>
					</defs>
					{[1, 0.82].map((m, i) => {
						const r = R * m;
						const per = 2 * Math.PI * r;
						return <circle key={i} cx={cx} cy={cy} r={r} fill="none" stroke={`url(#g${index})`} strokeWidth={i ? 1 : 2} strokeDasharray={per} strokeDashoffset={per * (1 - k)} transform={`rotate(${-90 + t * (i ? -12 : 8)} ${cx} ${cy})`} opacity={0.75} />;
					})}
				</svg>
			</AbsoluteFill>
		);
	}
	if (T.mg === 'blobs') {
		// playful dots pop in around the frame on each cut
		return (
			<AbsoluteFill style={{pointerEvents: 'none'}}>
				{Array.from({length: 6}).map((_, i) => {
					const r = (q: string) => random(`blob-${index}-${i}-${q}`);
					const sp = spring({frame: frame - i * 2, fps, config: {damping: 8, stiffness: 180}});
					const out = interpolate(frame, [fps * 1.1, fps * 1.5], [1, 0], clamp);
					const size = width * (0.04 + r('s') * 0.06);
					const edge = r('e') > 0.5;
					return <div key={i} style={{position: 'absolute', left: (edge ? r('x') * 0.2 : 0.8 + r('x') * 0.15) * width, top: (0.15 + r('y') * 0.7) * height, width: size, height: size, borderRadius: i % 3 === 0 ? 10 : '50%', background: i % 2 ? b.accent : '#ffffff', transform: `scale(${sp * out}) rotate(${r('r') * 90}deg)`, boxShadow: '0 8px 20px rgba(0,0,0,.25)'}} />;
				})}
			</AbsoluteFill>
		);
	}
	if (T.mg === 'algebra') {
		// +, =, ² and × pop around the panel on every cut, in the logo's crimson and navy
		const P = L.panel ?? {x: width * 0.1, y: height * 0.3, w: width * 0.8, h: height * 0.4, radius: 0};
		const glyphs = ['+', '=', '²', '×', '−', 'c²'];
		const spots = P.w > width * 0.8 ? [[0.06, -0.14], [0.94, -0.12], [0.1, 1.13], [0.9, 1.15], [0.32, 1.2], [0.68, 1.1]] : [[-0.06, 0.08], [1.05, 0.2], [-0.08, 0.62], [1.06, 0.78], [0.5, -0.05], [1.04, 0.47]];
		const k = Math.min(width, height) / 1080;
		return (
			<AbsoluteFill style={{pointerEvents: 'none'}}>
				{spots.map(([sx, sy], i) => {
					const g = glyphs[(i + index) % glyphs.length];
					const sp = spring({frame: frame - i * 2, fps, config: {damping: 9, stiffness: 170}});
					const out = interpolate(frame, [dur - 8, dur], [1, 0], clamp);
					const drift = Math.sin((frame + i * 20) / 22) * 6;
					return <div key={i} style={{position: 'absolute', left: P.x + sx * P.w, top: P.y + sy * P.h + drift, translate: '-50% -50%', fontFamily: c.head, fontWeight: 900, fontSize: (i % 2 ? 64 : 92) * k, lineHeight: 1, color: i % 2 ? b.primary : b.accent, scale: `${sp * out}`, rotate: `${(1 - sp) * (i % 2 ? 40 : -40)}deg`}}>{g}</div>;
				})}
			</AbsoluteFill>
		);
	}
	if (T.mg === 'orbs') {
		// a soft light orb glides across each cut
		const k = ease(-4, 22);
		return (
			<AbsoluteFill style={{pointerEvents: 'none', mixBlendMode: 'screen'}}>
				<div style={{position: 'absolute', width: width * 0.9, height: width * 0.9, borderRadius: '50%', left: interpolate(k, [0, 1], [-width * 0.6, width * 0.7]), top: height * (index % 2 ? 0.1 : 0.45), background: `radial-gradient(circle, ${b.accent}66 0%, transparent 65%)`, filter: 'blur(20px)'}} />
			</AbsoluteFill>
		);
	}
	return null;
};

// Film grain + vignette: takes the "digital" edge off generated imagery.
const Grain: React.FC<{amount: number}> = ({amount}) => {
	const frame = useCurrentFrame();
	const {width, height} = useVideoConfig();
	if (!amount) return null;
	return (
		<AbsoluteFill style={{pointerEvents: 'none'}}>
			<svg width={width} height={height} style={{opacity: amount, mixBlendMode: 'overlay'}}>
				<filter id="grain">
					<feTurbulence type="fractalNoise" baseFrequency="0.9" numOctaves={2} seed={frame % 12} />
					<feColorMatrix type="saturate" values="0" />
				</filter>
				<rect width="100%" height="100%" filter="url(#grain)" />
			</svg>
			<AbsoluteFill style={{background: 'radial-gradient(120% 90% at 50% 50%, transparent 55%, rgba(0,0,0,.45) 100%)'}} />
		</AbsoluteFill>
	);
};

const Footage: React.FC<{c: Ctx; blurred?: boolean}> = ({c, blurred}) => {
	const {fps} = useVideoConfig();
	const scenes = c.props.scenes;
	const N = c.T.cutFrames;
	return (
		<AbsoluteFill style={{background: '#000'}}>
			{scenes.map((s, i) => {
				const from = Math.round(s.startSec * fps);
				const dur = Math.round(s.durationSec * fps) + (i < scenes.length - 1 ? N : 0);
				return (
					<Sequence key={i} from={from} durationInFrames={dur} layout="none">
						<Shot c={c} scene={s} index={i} durationFrames={dur} blurred={blurred} />
					</Sequence>
				);
			})}
		</AbsoluteFill>
	);
};

// ---------- text ----------

const Kicker: React.FC<{c: Ctx; text: string; size: number}> = ({c, text, size}) => {
	const frame = useCurrentFrame();
	const {fps} = useVideoConfig();
	const s = spring({frame, fps, config: {damping: 14}});
	const {T, props, body} = c;
	const base: React.CSSProperties = {fontFamily: body, fontWeight: 800, fontSize: size, letterSpacing: size * 0.12, textTransform: 'uppercase'};
	if (T.kicker === 'line') {
		const line = <div style={{width: size * 2.2 * s, height: 2, background: T.emphasis === 'gold' ? GOLD : props.brand.accent}} />;
		return (
			<div style={{display: 'flex', alignItems: 'center', gap: size * 0.6, opacity: s}}>
				{line}
				<div style={{...base, fontWeight: 600, ...(T.emphasis === 'gold' ? goldText : {color: props.brand.accent}), textShadow: 'none'}}>{text}</div>
				{line}
			</div>
		);
	}
	if (T.kicker === 'tag') {
		return <div style={{...base, color: '#0b0b0b', background: props.brand.accent, padding: `${size * 0.3}px ${size * 0.7}px`, borderRadius: 6, transform: `rotate(-3deg) scale(${s})`, boxShadow: '0 8px 24px rgba(0,0,0,.35)'}}>{text}</div>;
	}
	return <div style={{...base, color: T.onAccent ?? '#0b0b0b', background: props.brand.accent, padding: `${size * 0.24}px ${size * 0.52}px`, borderRadius: 999, transform: `scale(${s})`}}>{text}</div>;
};

const Word: React.FC<{c: Ctx; text: string; emph: boolean; style?: React.CSSProperties}> = ({c, text, emph, style}) => {
	const frame = useCurrentFrame();
	const {T, props} = c;
	let e: React.CSSProperties = {};
	if (emph && T.emphasis === 'color') e = {color: props.brand.accent};
	if (emph && T.emphasis === 'gold') e = {...goldText, backgroundPosition: `${(frame * 2) % 200}% 0`, textShadow: 'none', filter: 'drop-shadow(0 4px 14px rgba(0,0,0,.6))'};
	if (emph && T.emphasis === 'highlight') e = {background: props.brand.accent, color: T.onAccent ?? '#0b0b0b', padding: '0 0.12em', borderRadius: 8, textShadow: 'none', WebkitTextStroke: '0px transparent'};
	return <span style={{display: 'inline-block', marginRight: '0.22em', ...style, ...e}}>{text}</span>;
};

const Hook: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {fps, height} = useVideoConfig();
	const {props, L, T, head} = c;
	const words = parseEmphasis(props.hook.text);
	const end = props.hook.durationSec * fps;
	const out = interpolate(frame, [end - 6, end], [1, 0], clamp);
	const size = L.hookSize * T.hookScale;
	return (
		<AbsoluteFill style={{opacity: out}}>
			<div style={{position: 'absolute', left: L.textColumn.x, width: L.textColumn.w, top: L.hookY * height, transform: 'translateY(-50%)', textAlign: L.align, display: 'flex', flexDirection: 'column', alignItems: L.align === 'center' ? 'center' : 'flex-start', gap: 22}}>
				{props.hook.kicker ? <Kicker c={c} text={props.hook.kicker} size={L.captionSize * 0.42} /> : null}
				<div style={{fontFamily: head, fontWeight: T.headlineWeight, fontSize: size, lineHeight: T.upper ? 1.02 : 1.08, letterSpacing: `${T.tracking}em`, color: props.brand.text, textTransform: T.upper ? 'uppercase' : 'none', textWrap: 'balance', textShadow: T.paper ? 'none' : '0 6px 30px rgba(0,0,0,.65)'}}>
					{words.map((w, i) => {
						const s = spring({frame: frame - 3 - i * 3, fps, config: T.cut === 'fade' || T.cut === 'shine' ? {damping: 30, stiffness: 70} : {damping: 13, stiffness: 160}});
						const lift = T.cut === 'fade' || T.cut === 'shine' ? 24 : 60;
						return <Word key={i} c={c} text={w.text} emph={w.emph} style={{transform: `translateY(${(1 - s) * lift}px) scale(${0.85 + 0.15 * s})`, opacity: s}} />;
					})}
				</div>
			</div>
		</AbsoluteFill>
	);
};

const Captions: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {fps, height} = useVideoConfig();
	const {props, L, T, head, body} = c;
	const t = frame / fps;
	const chunk = props.captions.find((x) => t >= x.start && t < x.end);
	if (!chunk) return null;
	const cFrame = (t - chunk.start) * fps;
	const leave = interpolate(t, [chunk.end - 0.12, chunk.end], [1, 0], clamp);
	const enter = spring({frame: cFrame, fps, config: {damping: 16}});
	const style = T.caption;
	const elegant = style === 'elegant';
	const wrap: React.CSSProperties = {
		position: 'absolute',
		left: L.textColumn.x,
		width: L.textColumn.w,
		top: L.captionY * height,
		transform: `translateY(-50%) scale(${0.92 + 0.08 * enter})${style === 'sticker' ? ' rotate(-2deg)' : ''}`,
		transformOrigin: L.align === 'center' ? 'center' : 'left center',
		textAlign: L.align,
		opacity: leave,
		fontFamily: elegant ? head : body,
		fontWeight: elegant ? T.headlineWeight : T.bodyWeight,
		fontSize: L.captionSize * (elegant ? 0.86 : style === 'pill' || style === 'sticker' ? 0.82 : 1),
		lineHeight: 1.14,
		letterSpacing: elegant && T.upper ? '0.04em' : undefined,
		textTransform: T.upper && style !== 'pill' ? 'uppercase' : 'none',
		color: props.brand.text,
	};
	if (style === 'pop') Object.assign(wrap, {WebkitTextStroke: '2px rgba(0,0,0,.55)', textShadow: '0 4px 18px rgba(0,0,0,.7)'});
	if (elegant) Object.assign(wrap, {textShadow: '0 3px 22px rgba(0,0,0,.85)'});
	if (style === 'ink') Object.assign(wrap, {fontFamily: head, fontWeight: T.headlineWeight, letterSpacing: `${T.tracking}em`});
	// box / pill / sticker sit on a plate behind each line
	const plate: React.CSSProperties | null =
		style === 'box'
			? {background: 'rgba(8,8,10,.86)', padding: '0.06em 0.22em', borderRadius: 6}
			: style === 'pill'
				? {background: 'rgba(10,10,14,.62)', padding: '0.08em 0.4em', borderRadius: 999}
				: style === 'sticker'
					? {background: '#ffffff', color: '#111', padding: '0.06em 0.3em', borderRadius: 14, boxShadow: '0 10px 30px rgba(0,0,0,.35)'}
					: null;
	const words = chunk.words.map((w, i) => {
		const on = t >= w.start;
		const s = spring({frame: (t - w.start) * fps, fps, config: elegant ? {damping: 30, stiffness: 90} : {damping: 12, stiffness: 220}});
		return (
			<Word
				key={i}
				c={c}
				text={w.text}
				emph={w.emphasis && on}
				style={{...(plate ?? {}), opacity: on ? (elegant ? s : 1) : 0, transform: elegant ? `translateY(${(1 - s) * 16}px)` : `scale(${on ? 0.7 + 0.3 * s : 0.7})`, marginRight: plate ? '0.12em' : '0.24em', marginBottom: plate ? '0.12em' : undefined}}
			/>
		);
	});
	return (
		<div style={wrap}>
			{words}
			{elegant ? (
				<div style={{height: 3, width: `${30 * enter}%`, margin: L.align === 'center' ? '18px auto 0' : '18px 0 0', background: T.emphasis === 'gold' ? GOLD : props.brand.accent, borderRadius: 2}} />
			) : null}
		</div>
	);
};

// Big number / price on a scene ("₹2,499", "30 MIN", "22K").
// "1,200+" counts 0 -> 1,200; "4.6★" counts 0.0 -> 4.6; "₹199" keeps its prefix.
const countUp = (text: string, k: number) => {
	const m = text.match(/^([^\d]*)(\d[\d,]*(?:\.\d+)?)(.*)$/);
	if (!m || k >= 1) return text;
	const [, pre, num, post] = m;
	const dec = num.includes('.') ? num.split('.')[1].length : 0;
	const v = parseFloat(num.replace(/,/g, '')) * k;
	const body = num.includes(',') ? v.toLocaleString('en-IN', {maximumFractionDigits: dec, minimumFractionDigits: dec}) : v.toFixed(dec);
	return pre + body + post;
};

const BigStat: React.FC<{c: Ctx; text: string; box?: Layout['panel']}> = ({c, text: raw, box}) => {
	const frame = useCurrentFrame();
	const {fps, height} = useVideoConfig();
	const {L, T, props, head} = c;
	const s = spring({frame: frame - 4, fps, config: {damping: 12, stiffness: 140}});
	const text = countUp(raw, interpolate(frame, [4, 4 + fps * 0.7], [0, 1], {...clamp, easing: Easing.out(Easing.cubic)}));
	if (T.paper && L.panel) {
		const P = L.panel;
		return (
			<div style={{position: 'absolute', left: P.x + P.w / 2, top: P.y, translate: '-50% -55%', rotate: `${-4 + 4 * s}deg`, scale: `${0.5 + 0.5 * s}`, opacity: s, background: props.brand.accent, color: T.onAccent ?? '#fff', borderRadius: 20, padding: '6px 34px', fontFamily: head, fontWeight: T.headlineWeight, fontSize: L.hookSize * 0.82, lineHeight: 1.05, letterSpacing: `${T.tracking}em`, boxShadow: `0 20px 40px -12px ${props.brand.accent}99`, whiteSpace: 'nowrap'}}>
				{text}
			</div>
		);
	}
	const gold = T.emphasis === 'gold';
	return (
		<div style={{position: 'absolute', left: box ? box.x : L.textColumn.x, width: box ? box.w : L.textColumn.w, top: box ? box.y + box.h / 2 : L.hookY * height, transform: `translateY(-50%) scale(${0.6 + 0.4 * s})`, transformOrigin: box || L.align === 'center' ? 'center' : 'left center', textAlign: box ? 'center' : L.align, opacity: s}}>
			<span style={{fontFamily: head, fontWeight: T.headlineWeight, fontSize: L.hookSize * (box ? 2 : 1.35) * T.hookScale, lineHeight: 1, letterSpacing: `${T.tracking}em`, textTransform: T.upper ? 'uppercase' : 'none', ...(gold ? {...goldText, backgroundPosition: `${(frame * 2) % 200}% 0`, filter: 'drop-shadow(0 6px 24px rgba(0,0,0,.7))'} : {color: props.brand.accent, textShadow: T.paper ? 'none' : '0 8px 40px rgba(0,0,0,.6)'})}}>{text}</span>
		</div>
	);
};

const Wordmark: React.FC<{c: Ctx; size: number; color?: string; gold?: boolean}> = ({c, size, color, gold}) => {
	const {props, T, head} = c;
	return props.brand.logo ? (
		<Img src={src(props.brand.logo)} style={{height: size * 1.6, objectFit: 'contain'}} />
	) : (
		<div style={{fontFamily: head, fontWeight: T.headlineWeight, fontSize: size, letterSpacing: T.emphasis === 'gold' ? '0.12em' : 2, color: color ?? props.brand.text, textTransform: T.upper || T.emphasis === 'gold' ? 'uppercase' : 'none', lineHeight: 1, ...(gold ? goldText : {})}}>{props.brand.name}</div>
	);
};

const Bug: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {width, height} = useVideoConfig();
	const {L, T, props} = c;
	return (
		<div style={{position: 'absolute', left: T.paper ? width / 2 : L.safe.left * width, translate: T.paper ? '-50% 0' : undefined, top: (T.paper ? L.safe.top - 0.075 : L.safe.top) * height, opacity: interpolate(frame, [4, 14], [0, 0.95], clamp), display: 'flex', alignItems: 'center', gap: 12, filter: T.paper ? undefined : 'drop-shadow(0 3px 10px rgba(0,0,0,.6))'}}>
			{T.paper ? null : <div style={{width: 12, height: 12, borderRadius: T.radius > 20 ? 6 : 2, background: T.emphasis === 'gold' ? GOLD : props.brand.accent, transform: T.emphasis === 'gold' ? 'rotate(45deg)' : undefined}} />}
			<Wordmark c={c} size={Math.round(L.captionSize * (T.paper ? 0.8 : 0.56))} gold={T.emphasis === 'gold'} />
		</div>
	);
};

const Stars: React.FC<{rating: number; size: number; color: string}> = ({rating, size, color}) => (
	<span style={{fontSize: size, letterSpacing: size * 0.08, lineHeight: 1}}>
		{[0, 1, 2, 3, 4].map((i) => (
			<span key={i} style={{color: i < Math.round(rating) ? color : 'rgba(255,255,255,.25)'}}>★</span>
		))}
	</span>
);

const Price: React.FC<{c: Ctx; size: number; color?: string}> = ({c, size, color}) => {
	const o = c.props.offer;
	if (!o.price) return null;
	const gold = c.T.emphasis === 'gold';
	return (
		<div style={{display: 'flex', alignItems: 'baseline', gap: size * 0.3, justifyContent: 'center'}}>
			<span style={{fontFamily: c.head, fontWeight: c.T.headlineWeight, fontSize: size, lineHeight: 1, ...(gold ? goldText : {color: color ?? c.props.brand.text})}}>{o.price}</span>
			{o.mrp ? <span style={{fontFamily: c.body, fontWeight: 600, fontSize: size * 0.42, color: color ?? c.props.brand.text, opacity: 0.6, textDecoration: 'line-through'}}>{o.mrp}</span> : null}
		</div>
	);
};

const Burst: React.FC<{c: Ctx; text: string; size: number}> = ({c, text, size}) => {
	const frame = useCurrentFrame();
	const {fps} = useVideoConfig();
	const s = spring({frame: frame - 10, fps, config: {damping: 9, stiffness: 160}});
	const pts = Array.from({length: 24}, (_, i) => {
		const a = (i / 24) * Math.PI * 2;
		const r = i % 2 ? 40 : 50;
		return `${50 + r * Math.cos(a)}% ${50 + r * Math.sin(a)}%`;
	}).join(',');
	return (
		<div style={{width: size, height: size, display: 'flex', alignItems: 'center', justifyContent: 'center', background: c.props.brand.accent, clipPath: `polygon(${pts})`, transform: `rotate(${-12 + frame * 0.4}deg) scale(${s})`}}>
			<span style={{fontFamily: c.head, fontWeight: 900, fontSize: size * 0.26, color: '#0b0b0b', transform: `rotate(${12 - frame * 0.4}deg)`, textAlign: 'center', lineHeight: 0.95}}>{text}</span>
		</div>
	);
};

// Sticker with the offer, shown over the last body scene(s).
const OfferSticker: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {fps, width, height} = useVideoConfig();
	const {props, L, T} = c;
	const o = props.offer;
	if (!o.price && !o.badge && o.rating == null) return null;
	const s = spring({frame, fps, config: {damping: 13}});
	const k = (L.captionSize / 96) * 1.35;
	const top = (L.safe.top + (props.format === '9x16' ? 0.06 : 0.09)) * height;
	const left = L.panel ? L.textColumn.x : L.safe.left * width;
	const gold = T.emphasis === 'gold';
	return (
		<div style={{position: 'absolute', left, top, display: 'flex', alignItems: 'center', gap: 18 * k, transform: `translateX(${(1 - s) * -60}px)`, opacity: s}}>
			{o.badge && T.endCard === 'shop' ? <Burst c={c} text={o.badge} size={150 * k} /> : null}
			<div style={{background: gold ? 'rgba(0,0,0,.72)' : T.caption === 'sticker' ? '#fff' : 'rgba(10,10,14,.78)', border: gold ? '1.5px solid #d4a93c' : undefined, borderRadius: T.radius > 100 ? 24 * k : T.radius * k, padding: `${14 * k}px ${22 * k}px`, color: T.caption === 'sticker' ? '#111' : '#fff', boxShadow: '0 12px 30px rgba(0,0,0,.4)', display: 'flex', flexDirection: 'column', gap: 6 * k}}>
				{o.badge && T.endCard !== 'shop' ? <div style={{fontFamily: c.body, fontWeight: 800, fontSize: 24 * k, letterSpacing: 2, textTransform: 'uppercase', ...(gold ? goldText : {color: props.brand.accent})}}>{o.badge}</div> : null}
				{o.price ? <Price c={c} size={56 * k} color={T.caption === 'sticker' ? '#111' : '#fff'} /> : null}
				{o.rating != null ? (
					<div style={{display: 'flex', alignItems: 'center', gap: 10 * k, fontFamily: c.body, fontWeight: 700, fontSize: 24 * k}}>
						<Stars rating={o.rating} size={26 * k} color={gold ? '#f6e27a' : '#ffc83d'} />
						<span>{o.rating.toFixed(1)}{o.reviews ? ` · ${o.reviews}` : ''}</span>
					</div>
				) : null}
			</div>
		</div>
	);
};

// ---------- creative cards (one per scene, optional) ----------

type CardSpec = NonNullable<AdProps['scenes'][number]['card']>;
// cards must read on a phone: bigger than caption-relative sizing
const cardScale = (c: Ctx) => (c.L.captionSize / 96) * (c.L.panel ? 1.25 : 1.38);

const cardBox = (c: Ctx): React.CSSProperties => {
	const gold = c.T.emphasis === 'gold';
	const light = c.T.caption === 'sticker' || c.T.endCard === 'menu' || !!c.T.paper;
	return {
		background: gold ? 'rgba(10,8,4,.82)' : light ? 'rgba(255,255,255,.96)' : 'rgba(12,12,18,.78)',
		color: c.T.paper ? c.props.brand.primary : light && !gold ? '#141414' : '#ffffff',
		border: gold ? '1.5px solid rgba(212,169,60,.8)' : c.T.paper ? `1px solid ${c.props.brand.primary}22` : '1px solid rgba(255,255,255,.12)',
		borderRadius: c.T.radius >= 100 ? 28 : Math.max(6, c.T.radius),
		boxShadow: c.T.paper ? `0 24px 50px -16px ${c.props.brand.primary}55` : '0 24px 60px rgba(0,0,0,.45)',
	};
};

// Social proof: a review card slides up, stars fill one by one, the quote types on.
const ReviewCard: React.FC<{c: Ctx; card: Extract<CardSpec, {type: 'review'}>}> = ({c, card}) => {
	const frame = useCurrentFrame();
	const {fps, width, height} = useVideoConfig();
	const k = cardScale(c);
	const s = spring({frame, fps, config: {damping: 15}});
	const chars = Math.round(interpolate(frame, [10, 10 + card.quote.length * 0.9], [0, card.quote.length], clamp));
	const gold = c.T.emphasis === 'gold';
	return (
		<div style={{position: 'absolute', left: c.L.textColumn.x, width: c.L.panel ? c.L.textColumn.w : c.L.textColumn.w, top: height * (c.L.panel ? 0.22 : 0.3), opacity: s, translate: `0 ${(1 - s) * 80}px`, ...cardBox(c), padding: `${28 * k}px ${32 * k}px`, display: 'flex', flexDirection: 'column', gap: 14 * k}}>
			<div style={{display: 'flex', gap: 6 * k}}>
				{[0, 1, 2, 3, 4].map((i) => {
					const on = spring({frame: frame - 4 - i * 3, fps, config: {damping: 9, stiffness: 200}});
					return <span key={i} style={{fontSize: 40 * k, lineHeight: 1, color: i < Math.round(card.rating) ? (gold ? '#f6e27a' : '#ffc83d') : 'rgba(128,128,128,.4)', scale: `${0.4 + 0.6 * on}`, display: 'inline-block'}}>★</span>;
				})}
			</div>
			<div style={{fontFamily: c.head, fontWeight: c.T.headlineWeight, fontSize: 46 * k, lineHeight: 1.18, textTransform: 'none', letterSpacing: 0, minHeight: 46 * k * 2.4}}>
				“{card.quote.slice(0, chars)}{chars < card.quote.length ? <span style={{opacity: 0.5}}>|</span> : '”'}
			</div>
			<div style={{fontFamily: c.body, fontWeight: 700, fontSize: 26 * k, opacity: 0.75, display: 'flex', alignItems: 'center', gap: 10 * k}}>
				<span style={{width: 34 * k, height: 34 * k, borderRadius: '50%', background: c.props.brand.accent, color: '#111', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 * k, fontWeight: 800}}>{card.name.slice(0, 1)}</span>
				{card.name}{card.detail ? ` · ${card.detail}` : ''}
				<span style={{marginLeft: 'auto', fontSize: 20 * k, color: '#1ba672', fontWeight: 800}}>✓ Verified buyer</span>
			</div>
		</div>
	);
};

// Product demo: labels pop out of pins on the photo, joined by a drawn line.
const Callouts: React.FC<{c: Ctx; card: Extract<CardSpec, {type: 'callouts'}>}> = ({c, card}) => {
	const frame = useCurrentFrame();
	const {fps, width, height} = useVideoConfig();
	const P = c.L.panel;
	const box = P ?? {x: 0, y: 0, w: width, h: height};
	const k = cardScale(c);
	return (
		<AbsoluteFill style={{pointerEvents: 'none'}}>
			{card.items.map((it, i) => {
				const d = 6 + i * 9;
				const pin = spring({frame: frame - d, fps, config: {damping: 10, stiffness: 180}});
				const line = interpolate(frame, [d + 3, d + 12], [0, 1], {...clamp, easing: Easing.out(Easing.cubic)});
				const px = box.x + it.x * box.w;
				const py = box.y + it.y * box.h;
				const left = it.x > 0.5;
				const len = Math.min(width, height) * 0.12;
				return (
					<div key={i}>
						<div style={{position: 'absolute', left: px - 14 * k, top: py - 14 * k, width: 28 * k, height: 28 * k, borderRadius: '50%', background: c.props.brand.accent, scale: `${pin}`, boxShadow: `0 0 0 ${10 * k * (1 + Math.sin(frame / 6 + i))}px ${c.props.brand.accent}33`}} />
						<div style={{position: 'absolute', top: py - 1.5, left: left ? px - len * line : px, width: len * line, height: 3, background: c.props.brand.accent}} />
						<div style={{position: 'absolute', top: py, left: left ? px - len - 12 * k : px + len + 12 * k, translate: `${left ? '-100%' : '0'} -50%`, opacity: line, ...cardBox(c), padding: `${10 * k}px ${18 * k}px`, fontFamily: c.body, fontWeight: 800, fontSize: 30 * k, whiteSpace: 'nowrap'}}>
							{it.text}
						</div>
					</div>
				);
			})}
		</AbsoluteFill>
	);
};

// Before / after: a wipe slider sweeps across, revealing the after shot.
const Split: React.FC<{c: Ctx; card: Extract<CardSpec, {type: 'split'}>}> = ({c, card}) => {
	const frame = useCurrentFrame();
	const {fps, width, height} = useVideoConfig();
	const P = c.L.panel;
	const box = P ?? {x: 0, y: 0, w: width, h: height, radius: 0};
	const k = cardScale(c);
	// hold on "before", sweep, settle at 50/50 so both read
	const pos = interpolate(frame, [0, fps * 0.5, fps * 1.3, fps * 1.7], [1, 1, 0.08, 0.5], {...clamp, easing: Easing.inOut(Easing.cubic)});
	const label = (text: string, side: 'l' | 'r') => (
		<div style={{position: 'absolute', whiteSpace: 'nowrap', top: side === 'l' ? box.y + box.h * 0.06 : box.y + box.h * 0.86, [side === 'l' ? 'left' : 'right']: (side === 'l' ? box.x : width - box.x - box.w) + 18 * k, ...cardBox(c), padding: `${8 * k}px ${16 * k}px`, fontFamily: c.body, fontWeight: 800, fontSize: (box.w < width * 0.6 ? 19 : 26) * k, letterSpacing: 2, textTransform: 'uppercase'}}>{text}</div>
	);
	return (
		<AbsoluteFill style={{pointerEvents: 'none'}}>
			<div style={{position: 'absolute', left: box.x, top: box.y, width: box.w, height: box.h, overflow: 'hidden', borderRadius: 'radius' in box ? box.radius : 0, clipPath: `inset(0 ${(1 - pos) * 100}% 0 0)`}}>
				<Img src={src(card.before)} style={{width: '100%', height: '100%', objectFit: 'cover', filter: 'saturate(.55) brightness(.8)'}} />
			</div>
			<div style={{position: 'absolute', top: box.y, height: box.h, left: box.x + box.w * pos - 2, width: 4, background: '#fff', boxShadow: '0 0 20px rgba(0,0,0,.5)'}}>
				<div style={{position: 'absolute', top: '50%', left: 2, width: 64 * k, height: 64 * k, translate: '-50% -50%', borderRadius: '50%', background: '#fff', color: '#111', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 28 * k, fontWeight: 900}}>⇆</div>
			</div>
			{pos > 0.15 ? label(card.beforeLabel, 'l') : null}
			{pos < 0.85 ? label(card.afterLabel, 'r') : null}
		</AbsoluteFill>
	);
};

// Urgency: a live HH:MM:SS countdown that actually ticks.
const Countdown: React.FC<{c: Ctx; card: Extract<CardSpec, {type: 'countdown'}>}> = ({c, card}) => {
	const frame = useCurrentFrame();
	const {fps, height} = useVideoConfig();
	const k = cardScale(c);
	const s = spring({frame, fps, config: {damping: 12}});
	const left = Math.max(0, card.hours * 3600 - 17 - Math.floor(frame / fps));
	const parts = [Math.floor(left / 3600), Math.floor((left % 3600) / 60), left % 60].map((n) => String(n).padStart(2, '0'));
	const tick = (frame % fps) / fps;
	return (
		<div style={{position: 'absolute', left: c.L.textColumn.x, width: c.L.textColumn.w, top: height * c.L.hookY, translate: '0 -50%', display: 'flex', flexDirection: 'column', alignItems: c.L.align === 'center' ? 'center' : 'flex-start', gap: 16 * k, opacity: s, scale: `${0.8 + 0.2 * s}`}}>
			<div style={{fontFamily: c.body, fontWeight: 800, fontSize: 28 * k, letterSpacing: 4, textTransform: 'uppercase', color: c.props.brand.accent}}>{card.label}</div>
			<div style={{display: 'flex', gap: 12 * k}}>
				{parts.map((p, i) => (
					<div key={i} style={{...cardBox(c), padding: `${14 * k}px ${18 * k}px`, fontFamily: c.head, fontWeight: c.T.headlineWeight, fontSize: 104 * k, lineHeight: 1, fontVariantNumeric: 'tabular-nums', translate: i === 2 ? `0 ${Math.max(0, 1 - tick * 6) * -10 * k}px` : undefined}}>
						{p}
					</div>
				))}
			</div>
			<div style={{display: 'flex', gap: 12 * k, fontFamily: c.body, fontWeight: 700, fontSize: 20 * k, opacity: 0.8, color: '#fff'}}>
				<span style={{width: 104 * k * 1.25}}>HRS</span><span style={{width: 104 * k * 1.25}}>MIN</span><span>SEC</span>
			</div>
		</div>
	);
};

// Benefits ticked off one by one.
const Checklist: React.FC<{c: Ctx; card: Extract<CardSpec, {type: 'checklist'}>}> = ({c, card}) => {
	const frame = useCurrentFrame();
	const {fps, height} = useVideoConfig();
	const k = cardScale(c);
	const s = spring({frame, fps, config: {damping: 15}});
	return (
		<div style={{position: 'absolute', left: c.L.textColumn.x, width: c.L.textColumn.w, top: height * (c.L.panel ? 0.2 : 0.27), opacity: s, translate: `0 ${(1 - s) * 60}px`, ...cardBox(c), padding: `${26 * k}px ${30 * k}px`, display: 'flex', flexDirection: 'column', gap: 16 * k}}>
			{card.title ? <div style={{fontFamily: c.head, fontWeight: c.T.headlineWeight, fontSize: 44 * k, lineHeight: 1.1, textTransform: c.T.upper ? 'uppercase' : 'none'}}>{card.title}</div> : null}
			{card.items.map((it, i) => {
				const on = spring({frame: frame - 8 - i * 8, fps, config: {damping: 11, stiffness: 190}});
				return (
					<div key={i} style={{display: 'flex', alignItems: 'center', gap: 16 * k, opacity: Math.min(1, on * 1.4), translate: `${(1 - on) * -30}px 0`}}>
						<span style={{flex: 'none', width: 44 * k, height: 44 * k, borderRadius: 12 * k, background: c.props.brand.accent, color: c.T.onAccent ?? '#111', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', fontSize: 28 * k, fontWeight: 900, scale: `${on}`}}>✓</span>
						<span style={{fontFamily: c.body, fontWeight: 700, fontSize: 36 * k, lineHeight: 1.2}}>{it}</span>
					</div>
				);
			})}
		</div>
	);
};

// Problem-agitation: the frame jolts, a red pulse and RGB split sell the pain.
const Agitate: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {fps} = useVideoConfig();
	const P = c.T.paper ? c.L.panel : null;
	const hit = interpolate(frame, [0, 3, 14], [1, 0.7, 0], clamp);
	const pulse = 0.25 + 0.15 * Math.sin((frame / fps) * Math.PI * 4);
	return (
		<AbsoluteFill style={P ? {pointerEvents: 'none', left: P.x, top: P.y, width: P.w, height: P.h, borderRadius: P.radius, overflow: 'hidden'} : {pointerEvents: 'none'}}>
			<AbsoluteFill style={{background: `radial-gradient(80% 70% at 50% 50%, transparent 40%, rgba(200,20,30,${pulse}) 100%)`}} />
			<AbsoluteFill style={{background: '#fff', opacity: hit * 0.35, mixBlendMode: 'overlay'}} />
			{[0, 1, 2, 3, 4].map((i) => {
				const r = random(`ag-${i}-${Math.floor(frame / 3)}`);
				return frame < 12 ? <div key={i} style={{position: 'absolute', left: 0, right: 0, top: `${r * 90}%`, height: `${2 + random(`h${i}`) * 4}%`, translate: `${(r - 0.5) * 80}px 0`, background: i % 2 ? 'rgba(255,0,60,.25)' : 'rgba(0,220,255,.2)', mixBlendMode: 'screen'}} /> : null;
			})}
		</AbsoluteFill>
	);
};

// Every placement from one brief: aspect tiles pop in one by one, each playing an ad.
const Formats: React.FC<{c: Ctx; card: Extract<CardSpec, {type: 'formats'}>}> = ({c, card}) => {
	const frame = useCurrentFrame();
	const {fps, width, height} = useVideoConfig();
	const P = c.L.panel ?? {x: width * 0.07, y: height * 0.3, w: width * 0.86, h: height * 0.45, radius: 0};
	const ratio = {'9x16': 9 / 16, '4x5': 4 / 5, '1x1': 1, '16x9': 16 / 9} as const;
	const label = {'9x16': '9:16 Reels', '4x5': '4:5 Feed', '1x1': '1:1 Feed', '16x9': '16:9 YouTube'} as const;
	// lay the tiles out on a white board that covers the panel area, widened to the text column
	const bx = width * 0.04;
	const bw = width * 0.92;
	const by = P.y;
	const bh = P.h;
	const n = card.items.length;
	const gap = bw * 0.03;
	const unit = (bw - gap * (n - 1)) / card.items.reduce((a, it) => a + ratio[it.format], 0);
	const tileH = Math.min(unit, bh * 0.78);
	let x = bx + (bw - (card.items.reduce((a, it) => a + ratio[it.format] * tileH, 0) + gap * (n - 1))) / 2;
	const k = Math.min(width, height) / 1080;
	return (
		<AbsoluteFill style={{background: c.T.paper ? 'transparent' : 'rgba(0,0,0,.6)'}}>
			<div style={{position: 'absolute', left: bx - 10, top: by - 10, width: bw + 20, height: bh + 20, background: '#ffffff', borderRadius: 24, opacity: interpolate(frame, [0, 6], [0, 1], clamp)}} />
			{card.items.map((it, i) => {
				const w = ratio[it.format] * tileH;
				const left = x;
				x += w + gap;
				const sp = spring({frame: frame - 4 - i * 6, fps, config: {damping: 12, stiffness: 160}});
				return (
					<div key={i} style={{position: 'absolute', left, top: by + (bh - tileH) / 2 - 20 * k, width: w, display: 'flex', flexDirection: 'column', gap: 10 * k, alignItems: 'center', opacity: sp, translate: `0 ${(1 - sp) * 60}px`}}>
						<div style={{width: w, height: tileH, borderRadius: 14 * k, overflow: 'hidden', boxShadow: '0 18px 40px rgba(19,33,77,.25)', background: '#000'}}>
							<OffthreadVideo src={src(it.src)} muted style={{width: '100%', height: '100%', objectFit: 'cover'}} />
						</div>
						<div style={{fontFamily: c.body, fontWeight: 800, fontSize: 22 * k, color: c.props.brand.primary, whiteSpace: 'nowrap'}}>{label[it.format]}</div>
					</div>
				);
			})}
		</AbsoluteFill>
	);
};

const Card: React.FC<{c: Ctx; card: CardSpec}> = ({c, card}) => {
	if (card.type === 'formats') return <Formats c={c} card={card} />;
	if (card.type === 'review') return <ReviewCard c={c} card={card} />;
	if (card.type === 'callouts') return <Callouts c={c} card={card} />;
	if (card.type === 'split') return <Split c={c} card={card} />;
	if (card.type === 'countdown') return <Countdown c={c} card={card} />;
	if (card.type === 'checklist') return <Checklist c={c} card={card} />;
	return <Agitate c={c} />;
};

// ---------- end cards ----------

const Chips: React.FC<{c: Ctx; size: number; dark?: boolean}> = ({c, size, dark}) => {
	const {chips} = c.props.offer;
	if (!chips.length) return null;
	const gold = c.T.emphasis === 'gold';
	return (
		<div style={{display: 'flex', flexWrap: 'wrap', justifyContent: 'center', gap: size * 0.5}}>
			{chips.map((x, i) =>
				gold ? (
					<span key={i} style={{fontFamily: c.body, fontWeight: 500, fontSize: size, letterSpacing: '0.18em', textTransform: 'uppercase', color: '#e9d39a'}}>
						{i ? <span style={{marginRight: size * 0.5, opacity: 0.6}}>◆</span> : null}
						{x}
					</span>
				) : (
					<span key={i} style={{fontFamily: c.body, fontWeight: 700, fontSize: size, color: dark ? '#111' : c.props.brand.text, background: dark ? 'rgba(0,0,0,.06)' : 'rgba(255,255,255,.14)', border: dark ? '1px solid rgba(0,0,0,.12)' : '1px solid rgba(255,255,255,.25)', padding: `${size * 0.3}px ${size * 0.7}px`, borderRadius: 999}}>
						{x}
					</span>
				),
			)}
		</div>
	);
};

const Button: React.FC<{c: Ctx; big: number; pulse: number; scale: number; outline?: boolean}> = ({c, big, pulse, scale, outline}) => {
	const {props, T} = c;
	const gold = T.emphasis === 'gold';
	return (
		<div
			style={{
				fontFamily: c.body,
				fontWeight: 800,
				fontSize: big * 0.46,
				letterSpacing: gold ? '0.16em' : undefined,
				textTransform: gold ? 'uppercase' : undefined,
				color: outline ? '#f6e27a' : T.onAccent ?? '#0b0b0b',
				background: outline ? 'transparent' : props.brand.accent,
				border: outline ? '2px solid #d4a93c' : undefined,
				padding: `${big * 0.2}px ${big * 0.55}px`,
				borderRadius: T.radius >= 100 ? 999 : T.radius,
				boxShadow: outline ? `0 0 ${30 * pulse}px rgba(246,226,122,.35)` : `0 0 ${40 * pulse}px ${props.brand.accent}88`,
				transform: `scale(${scale * pulse})`,
				whiteSpace: 'nowrap',
			}}
		>
			{props.cta.button}
		</div>
	);
};

const EndCard: React.FC<{c: Ctx}> = ({c}) => {
	const frame = useCurrentFrame();
	const {fps, width, height} = useVideoConfig();
	const {props, L, T, head, body} = c;
	const o = props.offer;
	const kind = T.endCard;
	const wipe = interpolate(frame, [0, kind === 'luxe' || kind === 'menu' ? 18 : 12], [0, 1], {...clamp, easing: Easing.out(Easing.exp)});
	const s = (d: number) => spring({frame: frame - d, fps, config: kind === 'luxe' ? {damping: 30, stiffness: 80} : {damping: 14}});
	const pulse = 1 + 0.035 * Math.sin((frame / fps) * Math.PI * 2.2) * s(22);
	const dense = (kind === 'shop' || kind === 'app' || kind === 'clean') && width >= height ? 0.78 : 1;
	const big = Math.min(L.hookSize * 1.05, width * 0.115) * (kind === 'luxe' ? 0.78 : 1) * dense;
	const pad = `${L.safe.top * height}px ${L.safe.right * width}px ${L.safe.bottom * height}px ${L.safe.left * width}px`;
	const bg = kind === 'paper'
		? `linear-gradient(${props.brand.primary}0d 1px, transparent 1px) 0 0 / 54px 54px, linear-gradient(90deg, ${props.brand.primary}0d 1px, transparent 1px) 0 0 / 54px 54px, #ffffff`
		: kind === 'luxe'
			? 'radial-gradient(70% 55% at 50% 40%, #2a1d0a 0%, #0b0805 60%, #000 100%)'
			: props.scenes.some((x) => x.kind !== 'studio')
				? `linear-gradient(160deg, ${props.brand.primary}cc 0%, ${props.brand.primary}b3 55%, #000000d9 100%)` // let the blurred photo breathe through
				: `linear-gradient(160deg, ${props.brand.primary}f2 0%, ${props.brand.primary}e6 55%, #000000f0 100%)`;
	const headline = (
		<div style={{fontFamily: head, fontWeight: T.headlineWeight, fontSize: big * (T.upper ? 1 : 0.86), lineHeight: 1.05, letterSpacing: `${T.tracking}em`, color: props.brand.text, textTransform: T.upper ? 'uppercase' : 'none', textWrap: 'balance', maxWidth: '100%', opacity: s(12), transform: `translateY(${(1 - s(12)) * 40}px)`, ...(kind === 'luxe' ? goldText : {})}}>
			{props.cta.headline}
		</div>
	);
	const sub = props.cta.sub ? <div style={{fontFamily: body, fontWeight: 600, fontSize: big * 0.3, color: kind === 'luxe' ? '#e9d39a' : kind === 'paper' ? props.brand.primary : props.brand.text, opacity: 0.85 * s(30), letterSpacing: kind === 'luxe' ? '0.08em' : undefined}}>{props.cta.sub}</div> : null;
	const code = o.code ? (
		<div style={{fontFamily: body, fontWeight: 800, fontSize: big * 0.3, color: kind === 'app' ? '#111' : props.brand.text, border: `2px dashed ${kind === 'app' ? '#111' : props.brand.accent}`, padding: `${big * 0.1}px ${big * 0.3}px`, borderRadius: 10, opacity: s(26), letterSpacing: 1}}>
			Use code <span style={{color: kind === 'app' ? props.brand.primary : props.brand.accent}}>{o.code}</span>
		</div>
	) : null;

	let content: React.ReactNode;
	if (kind === 'shop') {
		content = (
			<>
				<div style={{transform: `scale(${s(4)})`}}><Wordmark c={c} size={Math.round(big * 0.5)} /></div>
				{o.item ? <div style={{fontFamily: body, fontWeight: 800, fontSize: big * 0.42, color: props.brand.text, opacity: s(8), textTransform: 'uppercase'}}>{o.item}</div> : null}
				<div style={{display: 'flex', alignItems: 'center', gap: big * 0.3, transform: `scale(${s(10)})`}}>
					{o.badge ? <Burst c={c} text={o.badge} size={big * 1.7} /> : null}
					<Price c={c} size={big * 1.15} />
				</div>
				{headline}
				<Chips c={c} size={big * 0.26} />
				{code}
				<Button c={c} big={big} pulse={pulse} scale={s(20)} />
			</>
		);
	} else if (kind === 'menu') {
		content = (
			<>
				<div style={{transform: `scale(${s(4)})`}}><Wordmark c={c} size={Math.round(big * 0.6)} /></div>
				<div style={{width: '100%', maxWidth: big * 9, background: 'rgba(255,248,236,.96)', color: '#2a1608', borderRadius: T.radius, padding: `${big * 0.4}px ${big * 0.5}px`, boxShadow: '0 30px 60px rgba(0,0,0,.45)', opacity: s(10), transform: `translateY(${(1 - s(10)) * 50}px)`, display: 'flex', flexDirection: 'column', gap: big * 0.18}}>
					<div style={{fontFamily: body, fontWeight: 800, fontSize: big * 0.22, letterSpacing: '0.3em', textTransform: 'uppercase', color: props.brand.primary}}>Chef's special</div>
					<div style={{display: 'flex', alignItems: 'baseline', gap: big * 0.2}}>
						<span style={{fontFamily: head, fontWeight: 800, fontSize: big * 0.62, lineHeight: 1.05, textAlign: 'left'}}>{o.item ?? props.cta.headline}</span>
						<span style={{flex: 1, borderBottom: '3px dotted rgba(42,22,8,.35)', minWidth: big * 0.4}} />
						{o.price ? <span style={{fontFamily: head, fontWeight: 800, fontSize: big * 0.62}}>{o.price}</span> : null}
					</div>
					{o.chips.length ? <div style={{fontFamily: body, fontWeight: 600, fontSize: big * 0.24, opacity: 0.75, textAlign: 'left'}}>{o.chips.join('  ·  ')}</div> : null}
				</div>
				{o.item ? headline : null}
				<Button c={c} big={big} pulse={pulse} scale={s(22)} />
				{sub}
			</>
		);
	} else if (kind === 'luxe') {
		const inset = Math.min(width, height) * 0.045;
		content = (
			<>
				<div style={{position: 'absolute', inset, border: '1.5px solid rgba(212,169,60,.7)', opacity: wipe}} />
				<div style={{position: 'absolute', inset: inset + 12, border: '1px solid rgba(212,169,60,.35)', opacity: wipe}} />
				<div style={{opacity: s(4), transform: `scale(${0.9 + 0.1 * s(4)})`}}><Wordmark c={c} size={Math.round(big * 0.72)} gold /></div>
				<div style={{width: big * 2 * s(8), height: 1.5, background: GOLD}} />
				{headline}
				{o.item ? <div style={{fontFamily: body, fontWeight: 500, fontSize: big * 0.32, letterSpacing: '0.2em', textTransform: 'uppercase', color: '#f3e7c4', opacity: s(16)}}>{o.item}</div> : null}
				{o.price ? <div style={{opacity: s(18)}}><Price c={c} size={big * 0.75} /></div> : null}
				<div style={{opacity: s(22)}}><Chips c={c} size={big * 0.22} /></div>
				<Button c={c} big={big * 0.9} pulse={pulse} scale={s(24)} outline />
				{sub}
			</>
		);
	} else if (kind === 'app') {
		const k = big / 100;
		content = (
			<>
				<div style={{transform: `scale(${s(4)})`}}><Wordmark c={c} size={Math.round(big * 0.55)} /></div>
				<div style={{width: '100%', maxWidth: 820 * k * 1.1, background: '#fff', borderRadius: T.radius * k * 1.2, padding: 40 * k, color: '#111', boxShadow: '0 30px 70px rgba(0,0,0,.45)', display: 'flex', flexDirection: 'column', gap: 18 * k, alignItems: 'stretch', textAlign: 'left', opacity: s(8), transform: `translateY(${(1 - s(8)) * 80}px)`}}>
					<div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 20 * k}}>
						<div style={{fontFamily: head, fontWeight: 800, fontSize: 52 * k, lineHeight: 1.1}}>{o.item ?? props.cta.headline}</div>
						{o.badge ? <div style={{fontFamily: body, fontWeight: 800, fontSize: 22 * k, background: props.brand.accent, color: '#111', padding: `${6 * k}px ${14 * k}px`, borderRadius: 10 * k, whiteSpace: 'nowrap'}}>{o.badge}</div> : null}
					</div>
					{o.rating != null ? (
						<div style={{display: 'flex', alignItems: 'center', gap: 12 * k, fontFamily: body, fontWeight: 700, fontSize: 28 * k}}>
							<span style={{background: '#1ba672', color: '#fff', padding: `${4 * k}px ${12 * k}px`, borderRadius: 8 * k}}>★ {o.rating.toFixed(1)}</span>
							{o.reviews ? <span style={{opacity: 0.6}}>{o.reviews}</span> : null}
						</div>
					) : null}
					{o.chips.length ? <div style={{fontFamily: body, fontWeight: 600, fontSize: 26 * k, opacity: 0.7}}>{o.chips.join('  •  ')}</div> : null}
					<div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 8 * k}}>
						<Price c={c} size={64 * k} color="#111" />
						<div style={{transform: `scale(${s(18) * pulse})`, fontFamily: body, fontWeight: 800, fontSize: 32 * k, background: props.brand.primary, color: '#fff', padding: `${16 * k}px ${36 * k}px`, borderRadius: 16 * k}}>{props.cta.button}</div>
					</div>
				</div>
				{o.code ? <div style={{background: '#fff', borderRadius: 14, padding: 2}}>{code}</div> : null}
				{o.item ? headline : null}
			</>
		);
	} else if (kind === 'paper') {
		content = (
			<>
				<div style={{opacity: s(2), scale: `${0.85 + 0.15 * s(2)}`}}>
					{props.brand.logo ? <Img src={src(props.brand.logo)} style={{width: Math.min(width * 0.62, 760), objectFit: 'contain'}} /> : <Wordmark c={c} size={Math.round(big * 0.7)} />}
				</div>
				<div style={{width: big * 1.6 * s(10), height: 4, background: props.brand.accent, borderRadius: 2}} />
				<div style={{fontFamily: head, fontWeight: T.headlineWeight, fontSize: big * 0.8, lineHeight: 1.05, letterSpacing: `${T.tracking}em`, color: props.brand.text, textWrap: 'balance', opacity: s(12), translate: `0 ${(1 - s(12)) * 40}px`}}>{props.cta.headline}</div>
				{o.price ? <div style={{fontFamily: body, fontWeight: 700, fontSize: big * 0.32, color: props.brand.primary, opacity: s(16)}}>{o.price}</div> : null}
				<Button c={c} big={big * 0.9} pulse={pulse} scale={s(20)} />
				<Chips c={c} size={big * 0.22} dark />
			</>
		);
	} else if (kind === 'clean') {
		content = (
			<>
				<div style={{transform: `scale(${s(4)})`}}><Wordmark c={c} size={Math.round(big * 0.6)} /></div>
				{o.rating != null ? (
					<div style={{display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8, opacity: s(8)}}>
						<Stars rating={o.rating} size={big * 0.5} color="#ffc83d" />
						<div style={{fontFamily: body, fontWeight: 700, fontSize: big * 0.26, color: props.brand.text, opacity: 0.85}}>{o.rating.toFixed(1)} / 5{o.reviews ? ` · ${o.reviews}` : ''}</div>
					</div>
				) : null}
				{headline}
				{o.price ? <Price c={c} size={big * 0.7} /> : null}
				{code}
				<Button c={c} big={big} pulse={pulse} scale={s(20)} />
				<Chips c={c} size={big * 0.22} />
			</>
		);
	} else {
		content = (
			<>
				<div style={{transform: `scale(${s(6)})`}}><Wordmark c={c} size={Math.round(big * 0.62)} /></div>
				{headline}
				{o.price ? <Price c={c} size={big * 0.7} /> : null}
				<Button c={c} big={big} pulse={pulse} scale={s(20)} />
				{sub}
				<Chips c={c} size={big * 0.24} />
			</>
		);
	}
	const layer = props.layer ?? 'full';
	const backdrop = (
		<>
			<AbsoluteFill style={{background: bg, backdropFilter: 'blur(26px)', clipPath: kind === 'luxe' || kind === 'menu' ? undefined : `inset(${(1 - wipe) * 100}% 0 0 0)`, opacity: kind === 'luxe' || kind === 'menu' ? wipe : 1}} />
			{kind === 'luxe' ? <Particles c={c} /> : null}
		</>
	);
	if (layer === 'base') return <AbsoluteFill>{backdrop}</AbsoluteFill>;
	return (
		<AbsoluteFill>
			{layer === 'overlay' ? null : backdrop}
			<AbsoluteFill style={{alignItems: 'center', justifyContent: 'center', flexDirection: 'column', gap: height * (kind === 'shop' || kind === 'app' ? 0.022 : 0.03), padding: pad, textAlign: 'center'}}>
				{content}
				{kind === 'menu' || kind === 'pill' || kind === 'luxe' ? null : sub}
			</AbsoluteFill>
			{o.disclaimer ? (
				<div style={{position: 'absolute', left: 0, right: 0, bottom: height * Math.max(0.03, L.safe.bottom * 0.45), textAlign: 'center', fontFamily: body, fontWeight: 600, fontSize: Math.max(18, big * 0.17), color: '#fff', opacity: 0.7 * s(20)}}>{o.disclaimer}</div>
			) : null}
			{T.particles === 'confetti' ? <Confetti c={c} /> : null}
		</AbsoluteFill>
	);
};

// ---------- audio ----------

const Sound: React.FC<{props: AdProps}> = ({props}) => {
	const {fps, durationInFrames} = useVideoConfig();
	const a = props.audio;
	const musicVol = (f: number) => {
		const t = f / fps;
		const inVo = a.voSegments.some(([s, e]) => t > s - 0.15 && t < e + 0.2);
		const base = inVo ? a.duckVolume : a.musicVolume;
		const fadeIn = interpolate(f, [0, 6], [0, 1], {extrapolateRight: 'clamp'});
		const fadeOut = interpolate(f, [durationInFrames - fps * 0.8, durationInFrames - 1], [1, 0], clamp);
		return base * fadeIn * fadeOut;
	};
	const L = props.layer ?? 'full';
	const want = (k: 'music' | 'sfx' | 'vo') => L === 'full' || L === k;
	if (L === 'base' || L === 'overlay') return null;
	return (
		<>
			{a.music && want('music') ? <Audio src={src(a.music)} volume={musicVol} /> : null}
			{a.vo && want('vo') ? <Audio src={src(a.vo)} /> : null}
			{(want('sfx') ? a.sfx ?? [] : []).map((s, i) => {
				const from = Math.max(0, Math.round(s.at * fps));
				if (from >= durationInFrames) return null;
				const len = s.dur ? Math.max(1, Math.round(s.dur * fps)) : durationInFrames - from;
				return (
					<Sequence key={`sfx${i}`} from={from} durationInFrames={Math.min(len, durationInFrames - from)} layout="none">
						<Audio src={src(s.src)} volume={s.volume} />
					</Sequence>
				);
			})}
		</>
	);
};

// ---------- composition ----------

export const Ad: React.FC<AdProps> = (props) => {
	const {fps, width, height} = useVideoConfig();
	const T = THEMES[props.template] ?? THEMES.bold;
	const L = T.paper ? paperLayout(props.format, width, height, props.panelShape) : layoutFor(props.format, width, height);
	const c: Ctx = {props, L, T, head: FONTS[props.brand.headlineFont ?? T.headline], body: FONTS[T.body]};
	const ctaFrom = Math.round(props.cta.startSec * fps);
	const total = Math.round(props.durationSec * fps);
	const studioOnly = props.scenes.every((s) => s.kind === 'studio');
	const P = studioOnly ? null : L.panel;
	const statBox = studioOnly ? L.panel : null;
	const offerFrom = props.offer.fromSec != null ? Math.round(props.offer.fromSec * fps) : null;
	const grade = T.grade(props.brand);
	const layer = props.layer ?? 'full';
	if (layer === 'music' || layer === 'sfx' || layer === 'vo') return <Sound props={props} />;
	// base = everything under the copy (footage, grade, motion graphics, grain);
	// overlay = the copy itself on transparency. full = both, as before.
	const base = layer !== 'overlay';
	const over = layer !== 'base';
	const effectCard = (card: CardSpec | null) => card?.type === 'agitate'; // blend-mode flash on the footage
	return (
		<AbsoluteFill style={{background: base ? '#000' : 'transparent'}}>
			{!base ? null : T.paper && L.panel ? (
				<>
					<AbsoluteFill style={{background: `linear-gradient(${props.brand.primary}0d 1px, transparent 1px) 0 0 / 54px 54px, linear-gradient(90deg, ${props.brand.primary}0d 1px, transparent 1px) 0 0 / 54px 54px, #ffffff`}} />
					<div style={{position: 'absolute', left: L.panel.x, top: L.panel.y, width: L.panel.w, height: L.panel.h, borderRadius: L.panel.radius, overflow: 'hidden', background: '#0b0f1d', boxShadow: `0 40px 80px -30px ${props.brand.primary}88, 0 0 0 10px #ffffff, 0 0 0 11px ${props.brand.primary}22`}}>
						<Footage c={c} />
					</div>
				</>
			) : P ? (
				<>
					<Footage c={c} blurred />
					<AbsoluteFill style={{background: `linear-gradient(90deg, ${props.brand.primary}cc 0%, ${props.brand.primary}55 45%, transparent 70%)`}} />
					<div style={{position: 'absolute', left: P.x, top: P.y, width: P.w, height: P.h, borderRadius: T.emphasis === 'gold' ? 6 : P.radius, overflow: 'hidden', boxShadow: '0 30px 80px rgba(0,0,0,.6)', outline: T.emphasis === 'gold' ? '2px solid rgba(212,169,60,.8)' : `3px solid ${props.brand.accent}55`}}>
						<Footage c={c} />
						<AbsoluteFill style={{background: grade, opacity: 0.6}} />
					</div>
				</>
			) : (
				<>
					<Footage c={c} />
					<AbsoluteFill style={{background: grade}} />
				</>
			)}
			{base ? (
				<Sequence durationInFrames={ctaFrom}>
					<Particles c={c} />
				</Sequence>
			) : null}
			{!base ? null : props.scenes.map((s, i) => {
				const from = Math.round(s.startSec * fps);
				const dur = Math.min(Math.round(s.durationSec * fps), ctaFrom - from);
				// starts a few frames early so a wipe can cover the cut
				const lead = i === 0 ? 0 : 8;
				return dur > 0 ? (
					<Sequence key={`mg${i}`} from={from - lead} durationInFrames={dur + lead}>
						<Sequence from={lead} layout="none">
							<Accent c={c} index={i} dur={dur} />
						</Sequence>
					</Sequence>
				) : null;
			})}
			{!over ? null : props.scenes.map((s, i) =>
				s.big && i > 0 ? (
					<Sequence key={i} from={Math.round(s.startSec * fps)} durationInFrames={Math.max(1, Math.min(Math.round(s.durationSec * fps), ctaFrom - Math.round(s.startSec * fps)))}>
						<BigStat c={c} text={s.big} box={statBox} />
					</Sequence>
				) : null,
			)}
			{props.scenes.map((s, i) =>
				s.card && (effectCard(s.card) ? base : over) ? (
					<Sequence key={`card${i}`} from={Math.round(s.startSec * fps)} durationInFrames={Math.max(1, Math.min(Math.round(s.durationSec * fps), ctaFrom - Math.round(s.startSec * fps)))}>
						<Card c={c} card={s.card} />
					</Sequence>
				) : null,
			)}
			{over ? (
				<>
					<Sequence durationInFrames={Math.round(props.hook.durationSec * fps)}>
						<Hook c={c} />
					</Sequence>
					<Sequence durationInFrames={ctaFrom}>
						<Captions c={c} />
						<Bug c={c} />
					</Sequence>
				</>
			) : null}
			{/* the offer sticker rides every scene from fromSec on, except scenes whose card needs the space */}
			{over && offerFrom != null && offerFrom < ctaFrom
				? props.scenes.map((sc, i) => {
						const f0 = Math.max(offerFrom, Math.round(sc.startSec * fps));
						const f1 = Math.min(ctaFrom, Math.round((sc.startSec + sc.durationSec) * fps), i + 1 < props.scenes.length ? Math.round(props.scenes[i + 1].startSec * fps) : ctaFrom);
						const busy = sc.card && ['review', 'checklist', 'countdown'].includes(sc.card.type);
						return f1 > f0 && !busy ? (
							<Sequence key={`offer${i}`} from={f0} durationInFrames={f1 - f0}>
								<OfferSticker c={c} />
							</Sequence>
						) : null;
					})
				: null}
			<Sequence from={ctaFrom} durationInFrames={total - ctaFrom}>
				<EndCard c={c} />
			</Sequence>
			{base ? <Grain amount={T.grain} /> : null}
			<Sound props={props} />
			{props.showSafeZones ? <div style={{position: 'absolute', left: L.safe.left * width, top: L.safe.top * height, right: L.safe.right * width, bottom: L.safe.bottom * height, outline: '4px dashed #ff2d55'}} /> : null}
		</AbsoluteFill>
	);
};
