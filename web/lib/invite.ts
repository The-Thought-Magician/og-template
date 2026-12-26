/**
 * The invite a visitor opened and has not used yet. It outlives signing in, which a provider does
 * by leaving the site, and stays in this tab only.
 */
import type { Config } from "./api";

const KEY = "invite";

export const pendingInvite = () => sessionStorage.getItem(KEY);
export const keepInvite = (token: string) => sessionStorage.setItem(KEY, token);
export const dropInvite = () => sessionStorage.removeItem(KEY);

/** Where a person who has just signed in should go first, if anywhere. */
export const afterSignIn = (config: Config) => (config.teams && pendingInvite() ? "/invite" : null);
