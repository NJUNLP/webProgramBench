/**
 * Bundles the two adapter entry points against the API workspace so they can
 * run as plain Node scripts in the api image (which ships only the compiled
 * server bundle — no source tree and no node_modules).
 *
 * The files are copied to api/wcs/ during the image build, so imports of the
 * application resolve from there (../src/...). The output is self-contained
 * CommonJS, because the runtime stage installs no production dependencies and
 * /opt/wcs has no package.json, so Node treats .js there as CJS.
 */
import { defineConfig } from 'vite';

export default defineConfig({
    build: {
        outDir: 'dist-wcs',
        emptyOutDir: true,
        target: 'es2021',
        minify: false,
        ssr: true,
        rollupOptions: {
            input: {
                initialize: './wcs/initialize.ts',
                'export-endpoints': './wcs/export-endpoints.ts',
            },
            external: ['pg-native'],
            output: {
                format: 'cjs',
                entryFileNames: '[name].js',
                chunkFileNames: 'chunks/[name]-[hash].js',
            },
        },
    },
    ssr: {
        noExternal: true,
    },
});
