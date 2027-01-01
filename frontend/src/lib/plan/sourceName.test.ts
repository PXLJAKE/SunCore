// SPDX-License-Identifier: Apache-2.0
import { beforeEach, describe, expect, it } from 'vitest';
import { applyLanguage } from '../i18n/index.svelte';
import { sourceName } from './sourceName';

beforeEach(() => applyLanguage('en'));

describe('sourceName', () => {
  it('prefers the own label, then the template name, then the id', () => {
    expect(sourceName('load_profile')).toBe('Base load profile');
    expect(sourceName('generic.price_list')).not.toBe('generic.price_list');
    expect(sourceName('something.else')).toBe('something.else');
  });
});
