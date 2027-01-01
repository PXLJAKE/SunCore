// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { isRoleText, pickRoleTexts } from './role-texts.mjs';

describe('role texts', () => {
    it.each(['en', 'de'])('splits %s without losing or repeating a key', (lang) => {
        const file = new URL(`../src/lib/i18n/locales/${lang}.json`, import.meta.url);
        const text = readFileSync(file, 'utf8');
        const roles = JSON.parse(pickRoleTexts(text, true));
        const rest = JSON.parse(pickRoleTexts(text, false));
        expect(Object.keys(roles).length).toBeGreaterThan(50);
        expect(Object.keys(rest).some(isRoleText)).toBe(false);
        expect({ ...rest, ...roles }).toEqual(JSON.parse(text));
    });

    it('no source of the start page uses a late text', () => {
        const src = new URL('../src/', import.meta.url).pathname;
        const keys = Object.keys(
            JSON.parse(readFileSync(`${src}lib/i18n/locales/en.json`, 'utf8')),
        );
        const late = keys.filter(isRoleText);
        const queue = [`${src}main.ts`];
        const seen = new Set();
        while (queue.length > 0) {
            const file = queue.pop();
            if (seen.has(file)) continue;
            seen.add(file);
            const code = readFileSync(file, 'utf8');
            const used = late.filter(
                (key) => code.includes(`'${key}'`) || code.includes(`"${key}"`),
            );
            expect({ file, used }).toEqual({ file, used: [] });
            // Static imports only; `import type` is gone after the build.
            for (const m of code.matchAll(
                /^\s*(?:import|export)\s(?!type)[^;]*?from\s+'(\.[^']+)'/gm,
            )) {
                const base = resolve(dirname(file), m[1]);
                const hit = [base, `${base}.ts`].find(
                    (f) => /\.(ts|svelte)$/.test(f) && existsSync(f),
                );
                if (hit) queue.push(hit);
            }
        }
        expect(seen.size).toBeGreaterThan(20);
    });
});
