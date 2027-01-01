/** A month of the API, `YYYY-MM`, as words in UTC: "Jan 2027". */
export const monthText = (month: string) => new Date(`${month}-01T00:00:00Z`).toLocaleDateString("en", { timeZone: "UTC", month: "short", year: "numeric" });

/** The share of deals won, a fraction from the API, as whole per cent. */
export const shareText = (share: number) => `${Math.round(share * 100)}%`;
