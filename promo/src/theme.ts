// Brand tokens for the POM OS promo pipeline.
// Directions from Astra63 land here first; compositions read only from this file.
export const brand = {
  name: 'POM OS',
  tagline: 'Make your computer work for you.',
  secondary: 'Powered by Fedora',
  url: 'pom-os.com',
} as const;

export const colors = {
  cream: '#fff1df',
  creamBright: '#fffaf2',
  ruby: '#c11740',
  rubyBright: '#e5315b',
  rubyDeep: '#8c1033',
  plum: '#60273f',
  plumDeep: '#4e142b',
  ink: '#2b1620',
  white: '#ffffff',
} as const;

// Loaded in fonts.ts.
export const fonts = {
  display: "'POM Display', serif",
  body: "'POM Body', sans-serif",
} as const;
