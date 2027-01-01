"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { home } from "@/content/home";
import { Icon } from "@/components/icon";
import { QUIET_LINK } from "@/components/public-page";
import { useSession } from "@/components/session";
import { afterSignIn } from "@/lib/invite";

export default function Home() {
  const { config, user } = useSession();
  const router = useRouter();

  useEffect(() => {
    if (user) router.replace(afterSignIn(config) ?? (config.insights ? "/insights" : "/account"));
  }, [user, config, router]);

  if (user) return null;
  const plans = config.payments && (
    <Plans
      proPrice={config.pro_price}
      insights={config.insights}
      freeLimit={config.free_daily_limit}
      proLimit={config.pro_daily_limit}
    />
  );
  return (
    <div className="mx-auto max-w-6xl px-4">
      <title>{config.app_name}</title>
      {config.insights ? (
        <Insights>{plans}</Insights>
      ) : (
        <>
          <Plain name={config.app_name} />
          {plans}
        </>
      )}
    </div>
  );
}

function Insights({ children }: { children: React.ReactNode }) {
  const { hero, howItWorks, followUp, questions, closing, actions } = home;
  return (
    <>
      <section className="grid gap-10 py-12 md:py-16 lg:grid-cols-12 lg:items-center lg:gap-12">
        <div className="lg:col-span-5">
          <h1 className="text-4xl leading-[1.1] tracking-tight md:text-5xl">{hero.title}</h1>
          <p className="mt-4 max-w-prose">{hero.text}</p>
          <div className="mt-6 flex flex-wrap items-center gap-3">
            <Link href="/signup" className="button">
              {actions.signUp}
            </Link>
            <Link href="/login" className={QUIET_LINK}>
              {actions.logIn}
            </Link>
          </div>
        </div>
        <Sample />
      </section>

      <section className="border-t border-border py-12 md:py-16">
        <h2 className="text-2xl">{howItWorks.title}</h2>
        <ol className="mt-6 grid gap-6 md:grid-cols-3">
          {howItWorks.steps.map((step, index) => (
            <li key={step.title}>
              <span className="text-sm text-muted tabular-nums">{index + 1}</span>
              <h3 className="mt-1">{step.title}</h3>
              <p className="mt-2 max-w-prose">{step.detail}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className="grid gap-6 border-t border-border py-12 md:grid-cols-2 md:gap-12 md:py-16">
        <div>
          <h2 className="text-2xl">{followUp.title}</h2>
          <p className="mt-3 max-w-prose">{followUp.text}</p>
        </div>
        <div>
          <p className="text-xs text-muted">{followUp.caption}</p>
          <div className="mt-2 flex justify-end">
            <p className="max-w-prose rounded-lg border border-border bg-surface px-3 py-2">{followUp.question}</p>
          </div>
          <p className="mt-3 max-w-prose">{followUp.answer}</p>
        </div>
      </section>

      {children}

      <section className="border-t border-border py-12 md:py-16">
        <h2 className="text-2xl">{questions.title}</h2>
        <div className="mt-6 divide-y divide-border border-y border-border">
          {questions.items.map((item) => (
            <details key={item.question} className="py-3">
              <summary className="flex min-h-9 cursor-pointer items-center font-medium pointer-coarse:min-h-11">{item.question}</summary>
              <p className="mt-1 max-w-prose">{item.answer}</p>
            </details>
          ))}
        </div>
      </section>

      <section className="flex flex-col items-start gap-5 border-t border-border py-12 md:flex-row md:items-center md:justify-between md:py-16">
        <h2 className="text-2xl">{closing.title}</h2>
        <Link href="/signup" className="button">
          {actions.signUp}
        </Link>
      </section>
    </>
  );
}

/** The report as the product shows it. Its words and numbers are a sample, and it says so. */
function Sample() {
  const { example } = home.hero;
  return (
    <section aria-label={example.caption} className="panel lg:col-span-7">
      <div className="flex items-center justify-between gap-3 border-b border-border pb-3">
        <p className="flex min-w-0 items-center gap-2 text-sm font-medium">
          <Icon name="sparkles" className="size-4 shrink-0 text-muted" />
          {example.caption}
        </p>
        <span className="badge">Sample</span>
      </div>
      <p className="mt-3 text-xs text-muted">{example.source}</p>
      <ul className="list mt-3">
        {example.findings.map((finding) => (
          <li key={finding.title} className="grid gap-3 p-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-6">
            <div className="min-w-0">
              <h3 className="text-base">{finding.title}</h3>
              <p className="mt-1 text-sm">{finding.detail}</p>
            </div>
            <dl className="flex gap-6 sm:flex-col sm:gap-2 sm:text-right">
              {finding.evidence.map((item) => (
                <div key={item.label}>
                  <dt className="text-xs text-muted">{item.label}</dt>
                  <dd className="figure text-base tabular-nums">{item.value}</dd>
                </div>
              ))}
            </dl>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Plain({ name }: { name: string }) {
  const { plain, actions } = home;
  return (
    <section className="py-12 md:py-16">
      <h1 className="text-4xl leading-[1.1] tracking-tight">{name}</h1>
      <p className="mt-3">{plain.sentence}</p>
      <div className="mt-6 flex flex-wrap items-center gap-3">
        <Link href="/signup" className="button">
          {actions.signUp}
        </Link>
        <Link href="/login" className={QUIET_LINK}>
          {actions.logIn}
        </Link>
      </div>
    </section>
  );
}

function Plans({
  proPrice,
  insights,
  freeLimit,
  proLimit,
}: {
  proPrice: string | null;
  insights: boolean;
  freeLimit: number;
  proLimit: number;
}) {
  const { plans, actions } = home;
  const limit = insights ? plans.limit.reports : plans.limit.uses;
  return (
    <section className="border-t border-border py-12 md:py-16">
      <h2 className="text-2xl">{plans.title}</h2>
      <div className="mt-6 grid gap-4 md:grid-cols-2">
        <div className="panel">
          <h3>{plans.free}</h3>
          <p className="mt-2">{limit(freeLimit)}</p>
          <p className="mt-3 text-muted">{plans.freeNote}</p>
        </div>
        <div className="panel">
          <h3>{plans.pro}</h3>
          <p className="mt-2">{limit(proLimit)}</p>
          {proPrice && <p className="mt-3 text-xl font-medium tabular-nums">{proPrice}</p>}
          <p className="mt-3 text-pretty text-muted">{plans.cancel}</p>
        </div>
      </div>
      <Link href="/signup" className="button-quiet mt-6">
        {actions.signUp}
      </Link>
    </section>
  );
}
