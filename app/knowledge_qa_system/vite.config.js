import { defineConfig } from 'vite';
import { resolve } from 'path';

export default defineConfig({
    root: '.',
    base: '/static/dist/',
    build: {
        outDir: 'static/dist',
        emptyOutDir: true,
        manifest: true,
        rollupOptions: {
            input: {
                main: resolve(__dirname, 'static/js/main.js'),
                'shared/utils': resolve(__dirname, 'static/js/shared/utils.js'),
                'pages/dashboard': resolve(__dirname, 'static/js/pages/dashboard.js'),
                'pages/chat': resolve(__dirname, 'static/js/pages/chat.js'),
                'pages/crawl': resolve(__dirname, 'static/js/pages/crawl.js'),
                'pages/kb': resolve(__dirname, 'static/js/pages/kb.js'),
                'pages/files': resolve(__dirname, 'static/js/pages/files.js'),
                'pages/stats': resolve(__dirname, 'static/js/pages/stats.js'),
                'pages/settings': resolve(__dirname, 'static/js/pages/settings.js'),
                'pages/eval': resolve(__dirname, 'static/js/pages/eval.js'),
                'pages/keywords': resolve(__dirname, 'static/js/pages/keywords.js'),
                'pages/kw_manage': resolve(__dirname, 'static/js/pages/kw_manage.js'),
                'pages/profile': resolve(__dirname, 'static/js/pages/profile.js'),
                'services/kb': resolve(__dirname, 'static/js/services/knowledge_base_service.js'),
            },
            output: {
                entryFileNames: 'js/[name].[hash].js',
                chunkFileNames: 'js/[name].[hash].js',
                assetFileNames: 'css/[name].[hash].[ext]',
            },
        },
        minify: 'terser',
        terserOptions: {
            compress: {
                drop_console: true,
                drop_debugger: true,
            },
        },
        cssCodeSplit: true,
        assetsInlineLimit: 4096,
    },
    resolve: {
        alias: {
            '@': resolve(__dirname, 'static/js'),
        },
    },
});
