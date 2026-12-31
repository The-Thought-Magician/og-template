"use client";

import { notFound, usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, ApiError, type Config, type User } from "@/lib/api";

type Session = {
  config: Config;
  user: User | null;
  setUser: (user: User | null) => void;
  refresh: () => Promise<void>;
  /** The sentence to show for a failed call. An expired session also signs the user out. */
  fail: (error: unknown) => string;
};

const SessionContext = createContext<Session | null>(null);

const currentUser = () =>
  api<User>("GET", "/api/auth/me").catch((error: ApiError) => {
    if (error.status === 401) return null;
    throw error;
  });

// The forms and shared pages open from a link, and they never ask who the person is.
const PUBLIC_PAGE = /^\/(form|shared|stop)(\/|$)/;

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [config, setConfig] = useState<Config | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [error, setError] = useState("");
  const publicPage = PUBLIC_PAGE.test(usePathname());

  const load = useCallback(
    () =>
      Promise.all([
        api<Config>("GET", "/api/config"),
        publicPage ? Promise.resolve<User | null>(null) : currentUser(),
      ]).then(
        ([config, user]) => {
          setUser(user);
          setConfig(config);
        },
        (error: ApiError) => setError(error.message),
      ),
    [publicPage],
  );
  const refresh = useCallback(() => currentUser().then(setUser), []);
  const fail = useCallback((error: unknown) => {
    const { status, message } = error as ApiError;
    if (status === 401) setUser(null);
    return message;
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  if (!config) {
    return (
      <main className="mx-auto max-w-2xl px-4 py-8">
        <title>Loading</title>
        {error ? (
          <>
            <p role="alert" className="mb-4">
              {error}
            </p>
            <button
              className="button"
              onClick={() => {
                setError("");
                load();
              }}
            >
              Try again
            </button>
          </>
        ) : (
          <p role="status">Loading</p>
        )}
      </main>
    );
  }
  return <SessionContext value={{ config, user, setUser, refresh, fail }}>{children}</SessionContext>;
}

export const useSession = () => useContext(SessionContext)!;

/** The signed in user. Visitors are sent to the login page and get null meanwhile. */
export function useSignedIn() {
  const { user } = useSession();
  const router = useRouter();
  useEffect(() => {
    if (!user) router.replace("/login");
  }, [user, router]);
  return user;
}

/** For the insight pages, which do not exist while the feature is off. */
export function useInsightsUser() {
  const user = useSignedIn();
  if (!useSession().config.insights) notFound();
  return user;
}

/** For the assistant page, which exists only for its owner. */
export function useAssistantUser() {
  const user = useSignedIn();
  if (user && !user.assistant) notFound();
  return user;
}
