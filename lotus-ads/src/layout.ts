import type {Format} from './schema';

// Where text may go on each format. Fractions of frame size.
// 9:16 keeps clear of TikTok / Reels / Shorts UI: top bar, right action rail,
// and the bottom caption + CTA band.
export type Layout = {
	safe: {top: number; bottom: number; left: number; right: number};
	hookY: number; // centre of the hook block
	captionY: number; // centre of the caption card
	hookSize: number; // px
	captionSize: number; // px
	align: 'center' | 'left';
	// 16:9 only: footage sits in a panel on the right, text on the left.
	panel: null | {x: number; y: number; w: number; h: number; radius: number};
	textColumn: {x: number; w: number};
};

export type PanelShape = 'phone' | 'wide';

// White-page layout: copy sits above a framed panel holding the footage.
// 9:16 keeps everything inside the Reels-safe band (top 13%, bottom 24%).
export const paperLayout = (format: Format, W: number, H: number, shape: PanelShape): Layout => {
	if (format === '16x9') {
		const pw = shape === 'wide' ? W * 0.56 : H * 0.8 * (9 / 16);
		const ph = shape === 'wide' ? pw * (9 / 16) : H * 0.8;
		const base = layoutFor(format, W, H);
		return {...base, hookY: 0.42, captionY: 0.42, panel: {x: W - pw - W * 0.07, y: (H - ph) / 2, w: pw, h: ph, radius: 30}, textColumn: {x: W * 0.07, w: W - pw - W * 0.07 * 3}};
	}
	const tall = format === '9x16';
	const top = tall ? 0.335 : format === '4x5' ? 0.31 : 0.33;
	const bottom = tall ? 0.765 : 0.93;
	const ph = H * (bottom - top);
	let pw = shape === 'wide' ? W * 0.94 : ph * (9 / 16);
	let h = shape === 'wide' ? pw * (9 / 16) : ph;
	if (pw > W * 0.94) {
		pw = W * 0.94;
		h = pw * (16 / 9);
	}
	// wide work sits a little above centre of the band; the stat badge rides its top edge
	const y0 = shape === 'wide' ? H * top + (ph - h) * 0.42 : H * top;
	return {
		safe: tall ? {top: 0.13, bottom: 0.24, left: 0.07, right: 0.15} : {top: 0.06, bottom: 0.06, left: 0.07, right: 0.07},
		hookY: tall ? 0.247 : format === '4x5' ? 0.19 : 0.2,
		captionY: tall ? 0.247 : format === '4x5' ? 0.19 : 0.2,
		hookSize: tall ? 150 : 124,
		captionSize: tall ? 92 : 80,
		align: 'center',
		panel: {x: (W - pw) / 2, y: y0, w: pw, h, radius: shape === 'wide' ? 26 : 44},
		textColumn: {x: W * 0.07, w: W * 0.86},
	};
};

export const layoutFor = (format: Format, W: number, H: number): Layout => {
	switch (format) {
		case '9x16':
			return {
				safe: {top: 0.13, bottom: 0.24, left: 0.07, right: 0.15},
				hookY: 0.36,
				captionY: 0.62,
				hookSize: 150,
				captionSize: 96,
				align: 'center',
				panel: null,
				textColumn: {x: W * 0.07, w: W * 0.78},
			};
		case '4x5':
			return {
				safe: {top: 0.07, bottom: 0.1, left: 0.07, right: 0.07},
				hookY: 0.4,
				captionY: 0.74,
				hookSize: 124,
				captionSize: 84,
				align: 'center',
				panel: null,
				textColumn: {x: W * 0.07, w: W * 0.86},
			};
		case '1x1':
			return {
				safe: {top: 0.07, bottom: 0.08, left: 0.07, right: 0.07},
				hookY: 0.42,
				captionY: 0.76,
				hookSize: 112,
				captionSize: 78,
				align: 'center',
				panel: null,
				textColumn: {x: W * 0.07, w: W * 0.86},
			};
		case '16x9': {
			const ph = H * 0.86;
			const pw = ph * (4 / 5);
			return {
				safe: {top: 0.08, bottom: 0.1, left: 0.06, right: 0.06},
				hookY: 0.44,
				captionY: 0.7,
				hookSize: 120,
				captionSize: 80,
				align: 'left',
				panel: {x: W - pw - W * 0.06, y: (H - ph) / 2, w: pw, h: ph, radius: 28},
				textColumn: {x: W * 0.06, w: W - pw - W * 0.06 * 3},
			};
		}
	}
};
