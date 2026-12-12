import {z} from 'zod';
import {TEMPLATE_IDS} from './templates';

// Props for one rendered ad. The Python orchestrator (pipeline/run.py) builds
// these from a brief; every path is relative to public/ (staticFile).

export const FORMATS = {
	'9x16': {width: 1080, height: 1920},
	'1x1': {width: 1080, height: 1080},
	'4x5': {width: 1080, height: 1350},
	'16x9': {width: 1920, height: 1080},
} as const;

export const formatSchema = z.enum(['9x16', '1x1', '4x5', '16x9']);
export type Format = z.infer<typeof formatSchema>;

const word = z.object({
	text: z.string(),
	start: z.number(), // seconds, ad timeline
	end: z.number(),
	emphasis: z.boolean().default(false),
});

export const adSchema = z.object({
	format: formatSchema,
	fps: z.number().default(30),
	template: z.enum(TEMPLATE_IDS).default('bold'),
	panelShape: z.enum(['phone', 'wide']).default('phone'), // paper templates: frame for the footage
	brand: z.object({
		name: z.string(),
		primary: z.string(),
		accent: z.string(),
		text: z.string().default('#ffffff'),
		// Overrides the template's headline font when set.
		headlineFont: z
			.enum(['Anton', 'Oswald', 'Montserrat', 'Inter', 'Bebas Neue', 'Outfit', 'Playfair Display', 'Cinzel', 'Poppins'])
			.nullable()
			.default(null),
		logo: z.string().nullable().default(null),
	}),
	hook: z.object({
		text: z.string(),
		kicker: z.string().nullable().default(null),
		durationSec: z.number(),
	}),
	scenes: z.array(
		z.object({
			// video = footage, image = a photo (cover: Ken Burns, contain: product on
			// the studio backdrop), studio = no media, the template's own backdrop.
			kind: z.enum(['video', 'image', 'studio']).default('video'),
			src: z.string().nullable(),
			fit: z.enum(['cover', 'contain']).default('cover'),
			big: z.string().nullable().default(null), // large stat / price shown on the scene
			// camera move on a photo: push (in), pull (out), pan-left / pan-right, rise, tilt (2.5D)
			motion: z.enum(['push', 'pull', 'pan-left', 'pan-right', 'rise', 'tilt']).nullable().default(null),
			// Creative card laid over the scene (see Cards in Ad.tsx).
			card: z
				.discriminatedUnion('type', [
					z.object({type: z.literal('review'), quote: z.string(), name: z.string(), rating: z.number().default(5), detail: z.string().nullable().default(null)}),
					z.object({type: z.literal('callouts'), items: z.array(z.object({text: z.string(), x: z.number(), y: z.number()}))}),
					z.object({type: z.literal('split'), before: z.string(), beforeLabel: z.string().default('Before'), afterLabel: z.string().default('After')}),
					z.object({type: z.literal('countdown'), label: z.string(), hours: z.number().default(5)}),
					z.object({type: z.literal('checklist'), title: z.string().nullable().default(null), items: z.array(z.string())}),
					z.object({type: z.literal('agitate')}),
					z.object({type: z.literal('formats'), items: z.array(z.object({src: z.string(), format: z.enum(['9x16', '4x5', '1x1', '16x9'])}))}),
				])
				.nullable()
				.default(null),
			startSec: z.number(),
			durationSec: z.number(),
			focusX: z.number().default(0.5),
			focusY: z.number().default(0.5),
		}),
	),
	// Caption chunks (one card on screen at a time), already timed.
	captions: z.array(z.object({words: z.array(word), start: z.number(), end: z.number()})),
	// Commerce details. Every field optional: templates show what is there.
	offer: z
		.object({
			item: z.string().nullable().default(null), // product / dish name
			price: z.string().nullable().default(null),
			mrp: z.string().nullable().default(null), // struck-through original price
			badge: z.string().nullable().default(null), // "-40%", "NEW", "BESTSELLER"
			code: z.string().nullable().default(null), // coupon code
			rating: z.number().nullable().default(null),
			reviews: z.string().nullable().default(null), // "12k reviews"
			chips: z.array(z.string()).default([]), // "Free delivery", "BIS hallmarked"
			disclaimer: z.string().nullable().default(null),
			fromSec: z.number().nullable().default(null), // offer sticker appears here
		})
		.default({item: null, price: null, mrp: null, badge: null, code: null, rating: null, reviews: null, chips: [], disclaimer: null, fromSec: null}),
	cta: z.object({
		headline: z.string(),
		button: z.string(),
		sub: z.string().nullable().default(null),
		startSec: z.number(),
	}),
	audio: z.object({
		music: z.string().nullable().default(null),
		musicVolume: z.number().default(0.6),
		vo: z.string().nullable().default(null),
		duckVolume: z.number().default(0.18),
		voSegments: z.array(z.tuple([z.number(), z.number()])).default([]),
		// One-shot sound effects (whoosh on cuts, pops on card beats, ...),
		// scheduled by lotus_ads.build_props. `dur` trims a long/looping file.
		sfx: z
			.array(z.object({src: z.string(), at: z.number(), volume: z.number(), dur: z.number().nullable().default(null)}))
			.default([]),
	}),
	durationSec: z.number(),
	showSafeZones: z.boolean().default(false),
	// Render one layer of the ad for an editable timeline (OpenTimelineIO export):
	// full = the finished ad; base = footage, grade, motion graphics, grain and the
	// end-card backdrop (opaque); overlay = text, cards, captions, logo and end-card
	// content on transparency; music / sfx / vo = one audio stem, no picture.
	layer: z.enum(['full', 'base', 'overlay', 'music', 'sfx', 'vo']).default('full'),
});

export type AdProps = z.infer<typeof adSchema>;
