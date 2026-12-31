// SPDX-License-Identifier: AGPL-3.0-or-later
import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist', 'coverage']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2023,
      globals: globals.browser,
    },
  },
  {
    // Playwright specs and config run in Node; the callbacks given to `page.evaluate` run in the browser, so the
    // browser globals from the block above stay.
    files: ['e2e/**/*.ts', 'playwright.config.ts', 'playwright.walkthrough.config.ts', 'playwright.fresh.config.ts'],
    languageOptions: { globals: globals.node },
  },
  {
    // Code-based route definitions live alongside their components.
    files: ['src/router.tsx'],
    rules: { 'react-refresh/only-export-components': 'off' },
  },
])
