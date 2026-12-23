// SPDX-License-Identifier: Apache-2.0
// `locales/<lang>.json?roles`: the role texts split off by `scripts/role-texts.mjs`.
declare module '*.json?roles' {
  const messages: Readonly<Record<string, string>>;
  export default messages;
}
