"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, type User } from "@/lib/api";
import { afterSignIn } from "@/lib/invite";
import { track } from "@/lib/platforms";
import { CaptchaBox } from "./captcha";
import { PublicPage, QUIET_LINK } from "./public-page";
import { useSession } from "./session";

const MODES = {
  signup: {
    title: "Sign up",
    button: "Create account",
    autoComplete: "new-password",
    minLength: 8,
    other: { href: "/login", text: "I already have an account" },
  },
  login: {
    title: "Log in",
    button: "Log in",
    autoComplete: "current-password",
    minLength: undefined,
    other: { href: "/signup", text: "Create an account" },
  },
};

export function CredentialsForm({ mode, children }: { mode: keyof typeof MODES; children?: React.ReactNode }) {
  const { title, button, autoComplete, minLength, other } = MODES[mode];
  const { config, user, setUser } = useSession();
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [token, setToken] = useState("");
  const [attempt, setAttempt] = useState(0);
  const captcha = mode === "signup" ? config.platforms.captcha : undefined;

  useEffect(() => {
    if (user) router.replace(afterSignIn(config) ?? "/");
  }, [user, config, router]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      setUser(await api<User>("POST", `/api/auth/${mode}`, { email, password, ...(captcha && { captcha: token }) }));
      track(mode === "signup" ? "signed_up" : "logged_in");
    } catch (error) {
      // Not fail(): a 401 here means a wrong password, not an expired session.
      setError((error as Error).message);
      setBusy(false);
      setAttempt(attempt + 1);
    }
  }

  return (
    <PublicPage title={title}>
      {children}
      {config.sign_in.length > 0 && (
        <div className="flex flex-col gap-3">
          {config.sign_in.map((provider) => (
            <a key={provider.id} href={`/api/auth/oauth/${provider.id}`} className="button-quiet w-full">
              Continue with {provider.name}
            </a>
          ))}
          <p className="text-center text-sm text-muted">or use your email</p>
        </div>
      )}
      <form onSubmit={submit} className="panel flex flex-col gap-4">
        <label className="field">
          Email
          <input className="input" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <div className="flex flex-col gap-1">
          <label className="field">
            Password
            <input
              className="input"
              type="password"
              autoComplete={autoComplete}
              required
              minLength={minLength}
              maxLength={128}
              aria-describedby={minLength ? "password-hint" : undefined}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          {minLength && (
            <p id="password-hint" className="text-sm text-muted">
              At least 8 characters
            </p>
          )}
        </div>
        {captcha && <CaptchaBox name={captcha} settings={config.settings} attempt={attempt} onToken={setToken} />}
        {error && <p role="alert">{error}</p>}
        <button className="button w-full" disabled={busy || (!!captcha && !token)}>
          {button}
        </button>
        {mode === "login" && (
          <Link href="/forgot" className={QUIET_LINK}>
            Forgot your password?
          </Link>
        )}
        <Link href={other.href} className={QUIET_LINK}>
          {other.text}
        </Link>
      </form>
    </PublicPage>
  );
}
