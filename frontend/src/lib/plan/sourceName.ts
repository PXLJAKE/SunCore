// SPDX-License-Identifier: Apache-2.0
import { hasMessage, t, type MessageKey } from '../i18n/index.svelte';

/** Readable name of a forecast source: a translated label, the template's name, or the id itself. */
export function sourceName(id: string): string {
  const own = `fc.source.${id}`;
  if (hasMessage(own)) return t(own as MessageKey);
  const tpl = `template.${id}.name`;
  return hasMessage(tpl) ? t(tpl as MessageKey) : id;
}
