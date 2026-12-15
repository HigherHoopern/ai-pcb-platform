export type PaletteId =
  | 'dark-tech'
  | 'dark-finance'
  | 'dark-medical'
  | 'light-business'
  | 'light-fresh';

export type ThemePolarity = 'dark' | 'light';

export interface ThemePaletteMeta {
  id: PaletteId;
  name: string;
  polarity: ThemePolarity;
  desc: string;
  /** 3 canonical swatches: [background (60-70%), functional (20-30%), accent (10%)] */
  swatches: [string, string, string];
  swatchLabels: [string, string, string];
}

export const PALETTE_STORAGE_KEY = 'vulcan_palette';
export const LEGACY_THEME_STORAGE_KEY = 'vulcan_theme';
export const DEFAULT_PALETTE_ID: PaletteId = 'dark-tech';

export const THEME_PALETTES: ThemePaletteMeta[] = [
  {
    id: 'dark-tech',
    name: '深色科技',
    polarity: 'dark',
    desc: '炭黑 · 石墨灰 · 酸黄绿',
    swatches: ['#0F0F0F', '#282828', '#E1FD09'],
    swatchLabels: ['炭黑 #0F0F0F', '石墨灰 #282828', '酸黄绿 #E1FD09'],
  },
  {
    id: 'dark-finance',
    name: '深色金融',
    polarity: 'dark',
    desc: '深蓝灰 · 冷灰 · 亮橙',
    swatches: ['#263844', '#A0A1A3', '#F2743A'],
    swatchLabels: ['深蓝灰 #263844', '冷灰 #A0A1A3', '亮橙 #F2743A'],
  },
  {
    id: 'dark-medical',
    name: '深色医疗',
    polarity: 'dark',
    desc: '墨绿 · 银灰 · 酸绿',
    swatches: ['#062320', '#B4B9B4', '#58EB04'],
    swatchLabels: ['墨绿 #062320', '银灰 #B4B9B4', '酸绿 #58EB04'],
  },
  {
    id: 'light-business',
    name: '浅色商务',
    polarity: 'light',
    desc: '雾白 · 银灰 · 琥珀橙',
    swatches: ['#F2F7F8', '#DBE1E4', '#FABB56'],
    swatchLabels: ['雾白 #F2F7F8', '银灰 #DBE1E4', '琥珀橙 #FABB56'],
  },
  {
    id: 'light-fresh',
    name: '浅色清爽',
    polarity: 'light',
    desc: '冰白 · 灰蓝 · 柠檬黄',
    swatches: ['#F0F1F6', '#C2CADD', '#FDF4A5'],
    swatchLabels: ['冰白 #F0F1F6', '灰蓝 #C2CADD', '柠檬黄 #FDF4A5'],
  },
];

const VALID_IDS = new Set<string>(THEME_PALETTES.map((p) => p.id));

export function isPaletteId(value: string | null | undefined): value is PaletteId {
  return Boolean(value && VALID_IDS.has(value));
}

export function getPaletteMeta(id: PaletteId): ThemePaletteMeta {
  return THEME_PALETTES.find((p) => p.id === id) || THEME_PALETTES[0];
}

export function getInitialPalette(): PaletteId {
  if (typeof window === 'undefined') return DEFAULT_PALETTE_ID;
  try {
    const savedPalette = window.localStorage.getItem(PALETTE_STORAGE_KEY);
    if (isPaletteId(savedPalette)) return savedPalette;
    const legacy = window.localStorage.getItem(LEGACY_THEME_STORAGE_KEY);
    if (legacy === 'light') return 'light-business';
    if (legacy === 'dark') return 'dark-tech';
  } catch {
    // Ignore storage read errors in restricted contexts
  }
  return DEFAULT_PALETTE_ID;
}

export function applyPaletteToDom(paletteId: PaletteId): ThemePolarity {
  const meta = getPaletteMeta(paletteId);
  const polarity = meta.polarity;
  if (typeof document !== 'undefined') {
    const root = document.documentElement;
    root.setAttribute('data-palette', meta.id);
    root.setAttribute('data-theme', polarity);
    root.style.colorScheme = polarity;
    if (polarity === 'dark') root.classList.add('dark');
    else root.classList.remove('dark');
  }
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(PALETTE_STORAGE_KEY, meta.id);
      window.localStorage.setItem(LEGACY_THEME_STORAGE_KEY, polarity);
    } catch {
      // Ignore quota / privacy mode write failures
    }
  }
  return polarity;
}

export function subscribePaletteStorageSync(onSync: (palette: PaletteId) => void): () => void {
  if (typeof window === 'undefined') return () => {};
  const handler = (e: StorageEvent) => {
    if (e.key === PALETTE_STORAGE_KEY && isPaletteId(e.newValue)) {
      applyPaletteToDom(e.newValue);
      onSync(e.newValue);
    }
  };
  window.addEventListener('storage', handler);
  return () => window.removeEventListener('storage', handler);
}
