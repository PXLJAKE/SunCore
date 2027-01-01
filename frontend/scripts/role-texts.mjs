// SPDX-License-Identifier: Apache-2.0
// The role descriptions of the templates (`template.<id>.role.<role>`) and the texts of the battery
// step (`bat.*`, except what the "what if" view shows too) are only needed in setup and settings.
// They stay in the main catalogue files, but the build
// moves them into a lazy chunk per language, `locales/<lang>.json?roles`, out of the first paint.

export const isRoleText = (key) =>
    /^template\..+\.role\.[a-z0-9_]+$/.test(key) || /^bat\.(?!reserve$|strategy($|\.))/.test(key);

/** The catalogue JSON text with only the role descriptions, or without them. */
export function pickRoleTexts(text, roles) {
    const entries = Object.entries(JSON.parse(text));
    return JSON.stringify(Object.fromEntries(entries.filter(([key]) => isRoleText(key) === roles)));
}

/** Vite plugin. Outside a build the main catalogue stays complete (component tests, dev). */
export function roleTexts() {
    let build = false;
    return {
        name: 'suncore-role-texts',
        enforce: 'pre',
        configResolved(config) {
            build = config.command === 'build';
        },
        transform(code, id) {
            const hit = /\/src\/lib\/i18n\/locales\/(?:en|de)\.json(\?roles)?$/.exec(id);
            if (!hit || (!hit[1] && !build)) return null;
            const texts = pickRoleTexts(code, Boolean(hit[1]));
            // Vite's JSON plugin does not take ids with a query: hand it a module.
            return hit[1]
                ? { code: `export default ${texts};`, map: null, moduleType: 'js' }
                : { code: texts, map: null };
        },
    };
}
