// Industry templates. A template is a look + motion language: fonts, how captions
// and cuts behave, the colour grade, particles, the backdrop for media-free
// ("studio") scenes and which end card closes the ad. The brief still owns the
// brand colours; a template only decides how they are used.
import {loadFont as loadAnton} from '@remotion/google-fonts/Anton';
import {loadFont as loadOswald} from '@remotion/google-fonts/Oswald';
import {loadFont as loadMontserrat} from '@remotion/google-fonts/Montserrat';
import {loadFont as loadInter} from '@remotion/google-fonts/Inter';
import {loadFont as loadBebas} from '@remotion/google-fonts/BebasNeue';
import {loadFont as loadOutfit} from '@remotion/google-fonts/Outfit';
import {loadFont as loadPlayfair} from '@remotion/google-fonts/PlayfairDisplay';
import {loadFont as loadCinzel} from '@remotion/google-fonts/Cinzel';
import {loadFont as loadPoppins} from '@remotion/google-fonts/Poppins';
import {loadFont as loadArchivo} from '@remotion/google-fonts/Archivo';
import {loadFont as loadJakarta} from '@remotion/google-fonts/PlusJakartaSans';

const latin = {subsets: ['latin'] as 'latin'[]};
export const FONTS = {
	Anton: loadAnton('normal', latin).fontFamily,
	Oswald: loadOswald('normal', {weights: ['700'], ...latin}).fontFamily,
	Montserrat: loadMontserrat('normal', {weights: ['500', '800', '900'], ...latin}).fontFamily,
	Inter: loadInter('normal', {weights: ['600', '800'], ...latin}).fontFamily,
	'Bebas Neue': loadBebas('normal', latin).fontFamily,
	Outfit: loadOutfit('normal', {weights: ['500', '700', '800'], ...latin}).fontFamily,
	'Playfair Display': loadPlayfair('normal', {weights: ['600', '800'], ...latin}).fontFamily,
	Cinzel: loadCinzel('normal', {weights: ['600', '800'], ...latin}).fontFamily,
	Poppins: loadPoppins('normal', {weights: ['600', '800'], ...latin}).fontFamily,
	Archivo: loadArchivo('normal', {weights: ['700', '800', '900'], ...latin}).fontFamily,
	'Plus Jakarta Sans': loadJakarta('normal', {weights: ['500', '700', '800'], ...latin}).fontFamily,
} as const;
export type FontName = keyof typeof FONTS;

export const TEMPLATE_IDS = ['bold', 'ecommerce', 'beverage', 'restaurant', 'jewellery', 'cloudkitchen', 'd2c', 'lotusalgebra'] as const;
export type TemplateId = (typeof TEMPLATE_IDS)[number];

type Brand = {primary: string; accent: string; text: string};

export type Theme = {
	label: string;
	headline: FontName;
	headlineWeight: number;
	body: FontName;
	bodyWeight: number;
	upper: boolean; // uppercase hook + captions
	hookScale: number; // x layout.hookSize
	tracking: number; // hook letter-spacing, em
	emphasis: 'color' | 'gold' | 'highlight';
	caption: 'pop' | 'box' | 'elegant' | 'sticker' | 'pill' | 'ink';
	cut: 'flash' | 'fade' | 'shine' | 'slide' | 'zoom';
	cutFrames: number;
	grade: (b: Brand) => string; // CSS background laid over footage
	studio: (b: Brand) => string; // CSS background for media-free scenes
	particles: 'none' | 'bubbles' | 'sparkle' | 'steam' | 'confetti' | 'bokeh';
	endCard: 'pill' | 'shop' | 'menu' | 'luxe' | 'app' | 'clean' | 'paper';
	kicker: 'pill' | 'line' | 'tag';
	radius: number; // button / card corner radius, px at 1080 wide
	mg: 'bars' | 'wave' | 'frame' | 'rings' | 'blobs' | 'orbs' | 'algebra' | 'none'; // motion-graphics accent on every cut
	paper?: boolean; // white page: footage sits in a framed panel, ink-coloured type
	onAccent?: string; // text colour on an accent fill (default near-black)
	grain: number; // film grain opacity
};

const shade = 'linear-gradient(180deg, rgba(0,0,0,.45) 0%, rgba(0,0,0,0) 26%, rgba(0,0,0,0) 48%, rgba(0,0,0,.55) 100%)';

export const THEMES: Record<TemplateId, Theme> = {
	// The original look: loud, uppercase, punchy cuts. Travel, events, apps.
	bold: {
		label: 'Bold',
		headline: 'Anton', headlineWeight: 400, body: 'Inter', bodyWeight: 800,
		upper: true, hookScale: 1, tracking: 0, emphasis: 'color', caption: 'pop',
		cut: 'flash', cutFrames: 7, grade: () => shade,
		studio: (b) => `radial-gradient(120% 80% at 50% 30%, ${b.primary} 0%, #05070a 100%)`,
		particles: 'none', endCard: 'pill', kicker: 'pill', radius: 999, mg: 'bars', grain: 0.05,
	},
	// Sale energy: price tags, discount burst, fast whip cuts.
	ecommerce: {
		label: 'E-commerce',
		headline: 'Montserrat', headlineWeight: 900, body: 'Montserrat', bodyWeight: 800,
		upper: true, hookScale: 0.9, tracking: -0.01, emphasis: 'highlight', caption: 'box',
		cut: 'slide', cutFrames: 8, grade: () => shade,
		studio: (b) => `radial-gradient(circle at 92% 94%, ${b.accent} 0 16%, transparent 16.3%), radial-gradient(circle at 4% 8%, ${b.accent}33 0 10%, transparent 10.3%), linear-gradient(160deg, ${b.primary} 0%, ${b.primary} 55%, #3a0410 100%)`,
		particles: 'confetti', endCard: 'shop', kicker: 'tag', radius: 14, mg: 'bars', grain: 0.04,
	},
	// Drinks: cool liquid grade, rising bubbles, smooth zoom-dissolves.
	beverage: {
		label: 'Beverage',
		headline: 'Bebas Neue', headlineWeight: 400, body: 'Outfit', bodyWeight: 700,
		upper: true, hookScale: 1.12, tracking: 0.02, emphasis: 'color', caption: 'pill',
		cut: 'zoom', cutFrames: 10,
		grade: (b) => `linear-gradient(180deg, ${b.primary}66 0%, rgba(0,0,0,0) 30%, rgba(0,0,0,0) 55%, ${b.primary}aa 100%)`,
		studio: (b) => `radial-gradient(90% 60% at 50% 70%, ${b.accent}55 0%, ${b.primary} 45%, #020406 100%)`,
		particles: 'bubbles', endCard: 'pill', kicker: 'line', radius: 999, mg: 'wave', grain: 0.05,
	},
	// Dine-in: warm grade, serif type, slow dissolves, a menu card at the end.
	restaurant: {
		label: 'Restaurant',
		headline: 'Playfair Display', headlineWeight: 800, body: 'Inter', bodyWeight: 600,
		upper: false, hookScale: 0.92, tracking: 0, emphasis: 'color', caption: 'elegant',
		cut: 'fade', cutFrames: 14,
		grade: () => 'linear-gradient(180deg, rgba(40,18,4,.55) 0%, rgba(40,18,4,0) 30%, rgba(40,18,4,0) 50%, rgba(20,8,0,.7) 100%), rgba(255,140,40,.08)',
		studio: (b) => `radial-gradient(80% 70% at 50% 45%, ${b.primary} 0%, #140a04 100%)`,
		particles: 'steam', endCard: 'menu', kicker: 'line', radius: 18, mg: 'frame', grain: 0.08,
	},
	// Gold & jewellery: black + gold, light sweeps on every cut, sparkle.
	jewellery: {
		label: 'Gold & Jewellery',
		headline: 'Cinzel', headlineWeight: 800, body: 'Montserrat', bodyWeight: 500,
		upper: true, hookScale: 0.78, tracking: 0.06, emphasis: 'gold', caption: 'elegant',
		cut: 'shine', cutFrames: 14,
		grade: () => 'radial-gradient(120% 90% at 50% 45%, rgba(0,0,0,0) 40%, rgba(0,0,0,.7) 100%)',
		studio: () => 'radial-gradient(70% 55% at 50% 42%, #2a1d0a 0%, #0c0905 55%, #000 100%)',
		particles: 'sparkle', endCard: 'luxe', kicker: 'line', radius: 4, mg: 'rings', grain: 0.07,
	},
	// Delivery-first food brands: bright, rounded, sticker captions, an order card.
	cloudkitchen: {
		label: 'Cloud Kitchen',
		headline: 'Poppins', headlineWeight: 800, body: 'Poppins', bodyWeight: 800,
		upper: false, hookScale: 0.82, tracking: -0.01, emphasis: 'highlight', caption: 'sticker',
		cut: 'slide', cutFrames: 8, grade: () => shade,
		studio: (b) => `radial-gradient(circle at 20% 20%, ${b.accent}44 0 12%, transparent 12.5%), radial-gradient(circle at 85% 75%, ${b.accent}33 0 16%, transparent 16.5%), linear-gradient(160deg, ${b.primary} 0%, ${b.primary} 100%)`,
		particles: 'confetti', endCard: 'app', kicker: 'tag', radius: 28, mg: 'blobs', grain: 0.03,
	},
	// D2C / online brand: clean, social-native, rating + coupon proof.
	d2c: {
		label: 'Online Brand (D2C)',
		headline: 'Outfit', headlineWeight: 800, body: 'Outfit', bodyWeight: 700,
		upper: false, hookScale: 0.86, tracking: -0.02, emphasis: 'highlight', caption: 'pill',
		cut: 'zoom', cutFrames: 8, grade: () => shade,
		studio: (b) => `radial-gradient(60% 50% at 25% 25%, ${b.accent}66 0%, transparent 70%), radial-gradient(60% 60% at 80% 80%, ${b.primary}cc 0%, transparent 70%), linear-gradient(160deg, ${b.primary} 0%, #0d0d12 100%)`,
		particles: 'bokeh', endCard: 'clean', kicker: 'pill', radius: 22, mg: 'orbs', grain: 0.04,
	},
	lotusalgebra: {
		// Lotus Algebra house style: white graph paper, navy ink, logo crimson; work plays in a framed panel.
		label: 'Lotus Algebra',
		headline: 'Archivo', headlineWeight: 900, body: 'Plus Jakarta Sans', bodyWeight: 700,
		upper: false, hookScale: 0.74, tracking: -0.03, emphasis: 'highlight', caption: 'ink',
		cut: 'slide', cutFrames: 9, grade: () => 'transparent',
		studio: () => '#ffffff',
		particles: 'none', endCard: 'paper', kicker: 'pill', radius: 18, mg: 'algebra', grain: 0,
		paper: true, onAccent: '#ffffff',
	},
};



export const GOLD = 'linear-gradient(100deg, #8a6a1f 0%, #f6e27a 28%, #fff6c8 42%, #d4a93c 58%, #8a6a1f 100%)';
