/** The browser half of a captcha. The server check is in api/app/platforms/captcha/. */

export type Captcha = {
  /** Shows the widget in `element`. `onToken` gets "" when a token expires. Returns how to start again. */
  render(element: HTMLElement, onToken: (token: string) => void): Promise<() => void>;
};
