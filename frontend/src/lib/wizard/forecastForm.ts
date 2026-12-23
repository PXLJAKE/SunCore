// SPDX-License-Identifier: Apache-2.0
// Forecast section (v2) <-> form: the PV forecast sources (templates plus the entities of their
// roles, weight, Forecast.Solar config entry) and the load forecast inputs (workday sensor,
// weather entity, the mode of the machine-learning load model). Independent of the tariff, so the
// choice can be stored without prices. `min_history_days` has no form field and is carried
// through unchanged.
import type { ForecastConfig } from '../api/types';
import { emptyRef, fromRef, toRef, type RefField } from './forms';

type Source = NonNullable<ForecastConfig['sources']>[number];
type Learning = NonNullable<ForecastConfig['learning']>;
export type LoadMlMode = Learning['load_ml_mode'];

/** Defaults of the `learning` block (backend `LearningSettings`). */
export const DEFAULT_LEARNING: Learning = { min_history_days: 30, load_ml_mode: 'shadow' };

export interface ForecastForm {
  templateIds: string[];
  /** Per source (template id): role -> entity. Keyed per source, so two templates that use the
   * same role name (e.g. `today`) keep their own entities. Rows without an entity are not sent. */
  entities: Record<string, Record<string, RefField>>;
  /** Stored weighting per template id (carried through). */
  weights: Record<string, Pick<Source, 'weight_mode' | 'weight'>>;
  /** Energy dashboard sources: the config entries chosen (none = the only one there is;
   * several are added, one per roof plane). */
  configEntries: Record<string, string[]>;
  learning: ForecastConfig['learning'] | null;
  /** Optional inputs of the load forecast. */
  workday: RefField;
  weather: RefField;
}

export function emptyForecastForm(): ForecastForm {
  return {
    templateIds: [],
    entities: {},
    weights: {},
    configEntries: {},
    learning: null,
    workday: emptyRef(),
    weather: emptyRef(),
  };
}

export function forecastFormFromConfig(cfg: ForecastConfig | null): ForecastForm {
  if (!cfg) return emptyForecastForm();
  const form = emptyForecastForm();
  form.learning = cfg.learning;
  form.workday = fromRef(cfg.load?.workday);
  form.weather = fromRef(cfg.load?.weather);
  for (const source of cfg.sources ?? []) {
    const id = source.template_id;
    form.templateIds.push(id);
    form.weights[id] = { weight_mode: source.weight_mode, weight: source.weight };
    const chosen = source.config_entry_ids?.length
      ? [...source.config_entry_ids]
      : source.config_entry_id
        ? [source.config_entry_id]
        : [];
    if (chosen.length > 0) form.configEntries[id] = chosen;
    form.entities[id] = Object.fromEntries(
      Object.entries(source.entities ?? {}).map(([role, ref]) => [role, fromRef(ref)]),
    );
  }
  return form;
}

export function forecastFromForm(form: ForecastForm): ForecastConfig {
  const sources: Source[] = form.templateIds.map((id) => {
    const own: Record<string, NonNullable<ReturnType<typeof toRef>>> = {};
    for (const [role, field] of Object.entries(form.entities[id] ?? {})) {
      const ref = toRef(field);
      if (ref) own[role] = ref;
    }
    const weight = form.weights[id];
    const manual = weight?.weight_mode === 'manual' && weight.weight != null;
    const entries = [
      ...new Set((form.configEntries[id] ?? []).map((e) => e.trim()).filter(Boolean)),
    ];
    return {
      template_id: id,
      entities: own,
      weight_mode: manual ? 'manual' : 'auto',
      weight: manual ? weight.weight : null,
      config_entry_id: entries.length === 1 ? entries[0]! : null,
      ...(entries.length > 1 ? { config_entry_ids: entries } : {}),
    };
  });
  return {
    schema_version: 2,
    sources,
    learning: form.learning ?? DEFAULT_LEARNING,
    load: { workday: toRef(form.workday, false), weather: toRef(form.weather, false) },
  };
}

/** Toggle a forecast template; its entities are dropped when it is switched off. */
export function setForecastTemplate(
  form: ForecastForm,
  id: string,
  on: boolean,
  roles: readonly string[],
): void {
  const has = form.templateIds.includes(id);
  if (on) {
    if (!has) form.templateIds.push(id);
    ensureRoleFields(form, id, roles);
  } else if (has) {
    form.templateIds = form.templateIds.filter((x) => x !== id);
    delete form.entities[id];
    delete form.weights[id];
    delete form.configEntries[id];
  }
}

/** Give every role of a chosen template a (possibly empty) field to render. */
export function ensureRoleFields(form: ForecastForm, id: string, roles: readonly string[]): void {
  const own = (form.entities[id] ??= {});
  for (const role of roles) own[role] ??= emptyRef();
}

/** Mode of the machine-learning load model as the form holds it. */
export function loadMlMode(form: ForecastForm): LoadMlMode {
  return (form.learning ?? DEFAULT_LEARNING).load_ml_mode;
}

/** Set the mode of the machine-learning load model, keeping the other learning settings. */
export function setLoadMlMode(form: ForecastForm, mode: LoadMlMode): void {
  form.learning = { ...(form.learning ?? DEFAULT_LEARNING), load_ml_mode: mode };
}
