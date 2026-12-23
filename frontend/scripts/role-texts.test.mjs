// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { readFileSync } from 'node:fs';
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
});
