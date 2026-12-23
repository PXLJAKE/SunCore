// SPDX-License-Identifier: Apache-2.0
// Messages only the backend renders (ADR-0016 decision 6: its catalogue is generated from the
// frontend catalogues): the names and states of the MQTT entities and the notification texts.
// The panel never shows them, so the build leaves them out of the browser chunks (7-G, about
// 2 kB gzip per language). `backend-only.test.mjs` checks that no frontend source uses one.

/** Names of the `system` templates (`templates/system/*.yaml`): the wizard shows the brand from the
 * API, the names are only for the generated compatibility list. The test compares the ids. */
export const SYSTEM_TEMPLATES = [
    'e3dc.rscp',
    'enphase.envoy',
    'foxess.modbus',
    'fronius.solar',
    'goodwe.inverter',
    'huawei.solar',
    'kostal.plenticore_rest',
    'kostal.sunspec',
    'senec.home',
    'sigenergy.local',
    'sma.solar',
    'solaredge.modbus_multi',
    'solarman.inverter',
    'solax.modbus',
    'sonnen.battery',
    'sungrow.modbus',
    'tesla.energy_site',
    'tesla.powerwall',
    'victron.gx',
];
const SYSTEM_NAMES = new Set(SYSTEM_TEMPLATES.map((id) => `template.${id}.name`));

/** Key prefixes the frontend never renders. */
export const BACKEND_ONLY =
    /^(mqtt\.(entity|state)\.|notify\.(error|safety|proposal|program|ev_target|cheap_window|daily_summary)\.)/;

/** Whether the browser never needs this key. */
export const isBackendOnly = (key) => BACKEND_ONLY.test(key) || SYSTEM_NAMES.has(key);

/** The catalogue JSON text without the backend-only keys. */
export function stripBackendOnly(text) {
    const catalogue = JSON.parse(text);
    return JSON.stringify(
        Object.fromEntries(Object.entries(catalogue).filter(([key]) => !isBackendOnly(key))),
    );
}

/** Vite plugin: applies `stripBackendOnly` to the main catalogues before the JSON plugin. */
export function backendOnlyKeys() {
    return {
        name: 'suncore-backend-only-keys',
        enforce: 'pre',
        transform(code, id) {
            if (!/\/src\/lib\/i18n\/locales\/(en|de)\.json$/.test(id)) return null;
            return { code: stripBackendOnly(code), map: null };
        },
    };
}
