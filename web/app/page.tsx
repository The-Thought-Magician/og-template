"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { useSession } from "@/components/session";

export default function Home() {
  const { config, user } = useSession();
  const router = useRouter();

  useEffect(() => {
    if (user) router.replace(config.insights ? "/insights" : "/account");
  }, [user, config, router]);

  if (user) return null;
  return (
    <>
      <title>{config.app_name}</title>
      <h1>{config.app_name}</h1>
      <p className="mt-3">
        {config.insights ? "Get a short report on live data and ask questions about it." : "Create an account and manage your plan."}
      </p>
      <div className="mt-6 flex flex-wrap items-center gap-4">
        <Link href="/signup" className="button">
          Create an account
        </Link>
        <Link href="/login" className="link">
          I already have an account
        </Link>
      </div>
    </>
  );
}
