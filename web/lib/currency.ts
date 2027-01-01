/** How a currency's numbers are grouped: rupees as in India, such as 1,20,000, and the rest as the reader's browser does it. */
export const localeOf = (currency: string) => (currency === "INR" ? "en-IN" : undefined);
