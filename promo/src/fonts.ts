import {loadFont} from '@remotion/fonts';
import charisBold from '@fontsource/charis-sil/files/charis-sil-latin-700-normal.woff2';
import interRegular from '@fontsource/inter/files/inter-latin-400-normal.woff2';
import interBold from '@fontsource/inter/files/inter-latin-700-normal.woff2';

// Bundled so a render looks the same on every machine. Remotion holds each
// frame until these have loaded. Charis SIL is the open (OFL) descendant of
// Bitstream Charter. The family names are ours, so an installed copy of a
// font can never stand in for the bundled one.
loadFont({family: 'POM Display', url: charisBold, weight: '700'});
loadFont({family: 'POM Body', url: interRegular, weight: '400'});
loadFont({family: 'POM Body', url: interBold, weight: '700'});
