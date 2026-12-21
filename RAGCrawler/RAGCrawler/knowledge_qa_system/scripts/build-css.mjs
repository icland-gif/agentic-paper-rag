/**
 * Minify all CSS files for production.
 * Usage: node scripts/build-css.mjs
 */
import { readFileSync, writeFileSync, mkdirSync, existsSync, readdirSync } from 'fs';
import { join, dirname } from 'path';
import { fileURLToPath } from 'url';
import CleanCSS from 'clean-css';

const __dirname = dirname(fileURLToPath(import.meta.url));
const root = join(__dirname, '..');
const distDir = join(root, 'static', 'dist', 'css');

// Ensure output directories exist
mkdirSync(join(distDir, 'pages'), { recursive: true });

const cleanCSS = new CleanCSS({
    level: 2,
    format: false,
});

// Minify main style.css
const mainCss = readFileSync(join(root, 'static', 'css', 'style.css'), 'utf-8');
const mainResult = cleanCSS.minify(mainCss);
writeFileSync(join(distDir, 'style.min.css'), mainResult.styles);
console.log(`✓ css/style.css → dist/css/style.min.css (${(mainResult.styles.length / 1024).toFixed(1)} KB)`);

// Minify page CSS files
const pagesDir = join(root, 'static', 'css', 'pages');
if (existsSync(pagesDir)) {
    const pageFiles = readdirSync(pagesDir).filter(f => f.endsWith('.css'));
    for (const file of pageFiles) {
        const css = readFileSync(join(pagesDir, file), 'utf-8');
        const result = cleanCSS.minify(css);
        writeFileSync(join(distDir, 'pages', file), result.styles);
        console.log(`✓ css/pages/${file} → dist/css/pages/${file} (${(result.styles.length / 1024).toFixed(1)} KB)`);
    }
}

console.log('\nCSS build complete!');
