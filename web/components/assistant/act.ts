/** Posts to a path under /api/assistant and then loads the page's data again. */
export type Act = (path: string, body?: object) => Promise<boolean>;
