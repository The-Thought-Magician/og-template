"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { home } from "@/content/home";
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
      <section className="grid gap-12 py-16 md:py-24 lg:grid-cols-12 lg:items-center lg:gap-12">
        <div className="lg:col-span-5">
          <h1 className="text-4xl md:text-5xl">{hero.title}</h1>
          <p className="mt-4 max-w-prose">{hero.text}</p>
          <div className="mt-6 flex flex-wrap items-center gap-4">
            <Link href="/signup" className="button">
              {actions.signUp}
            </Link>
            <Link href="/login" className="link">
              {actions.logIn}
            </Link>
          </div>
        </div>
        <div className="panel lg:col-span-7">
          <p className="text-sm text-muted">{hero.example.caption}</p>
          <p className="mt-1">{hero.example.source}</p>
          <ul className="mt-6 grid gap-6">
            {hero.example.findings.map((finding) => (
              <li key={finding.title} className="border-t border-border pt-6 first:border-t-0 first:pt-0">
                <div className="flex flex-col gap-4 sm:flex-row sm:justify-between sm:gap-6">
                  <div className="max-w-prose">
                    <h2 className="text-lg">{finding.title}</h2>
                    <p className="mt-2">{finding.detail}</p>
                  </div>
                  <dl className="grid shrink-0 gap-3 sm:text-right">
                    {finding.evidence.map((item) => (
                      <div key={item.label}>
                        <dt className="text-sm text-muted">{item.label}</dt>
                        <dd className="figure">{item.value}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className="border-t border-border py-16 md:py-24">
        <h2>{howItWorks.title}</h2>
        <ol className="mt-8 grid gap-8 md:grid-cols-3">
          {howItWorks.steps.map((step, index) => (
            <li key={step.title}>
              <span className="text-muted tabular-nums">{index + 1}</span>
              <h3 className="mt-2">{step.title}</h3>
              <p className="mt-2 max-w-prose">{step.detail}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className="grid gap-8 border-t border-border py-16 md:grid-cols-2 md:gap-12 md:py-24">
        <div>
          <h2>{followUp.title}</h2>
          <p className="mt-4 max-w-prose">{followUp.text}</p>
        </div>
        <div>
          <p className="text-sm text-muted">{followUp.caption}</p>
          <div className="mt-3 flex justify-end">
            <p className="max-w-prose rounded-xl border border-border bg-surface px-4 py-3">{followUp.question}</p>
          </div>
          <p className="mt-4 max-w-prose">{followUp.answer}</p>
        </div>
      </section>

      {children}

      <section className="border-t border-border py-16 md:py-24">
        <h2>{questions.title}</h2>
        <div className="mt-6 divide-y divide-border border-y border-border">
          {questions.items.map((item) => (
            <details key={item.question} className="py-4">
              <summary className="flex min-h-11 cursor-pointer items-center font-medium">{item.question}</summary>
              <p className="mt-2 max-w-prose">{item.answer}</p>
            </details>
          ))}
        </div>
      </section>

      <section className="flex flex-col items-start gap-6 border-t border-border py-16 md:flex-row md:items-center md:justify-between md:py-24">
        <h2>{closing.title}</h2>
        <Link href="/signup" className="button">
          {actions.signUp}
        </Link>
      </section>
    </>
  );
}

function Plain({ name }: { name: string }) {
  const { plain, actions } = home;
  return (
    <section className="py-16 md:py-24">
      <h1>{name}</h1>
      <p className="mt-3">{plain.sentence}</p>
      <div className="mt-6 flex flex-wrap items-center gap-4">
        <Link href="/signup" className="button">
          {actions.signUp}
        </Link>
        <Link href="/login" className="link">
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
    <section className="border-t border-border py-16 md:py-24">
      <h2>{plans.title}</h2>
      <div className="mt-8 grid gap-6 md:grid-cols-2">
        <div className="panel">
          <h3>{plans.free}</h3>
          <p className="mt-2">{limit(freeLimit)}</p>
          <p className="mt-4 text-muted">{plans.freeNote}</p>
        </div>
        <div className="panel">
          <h3>{plans.pro}</h3>
          <p className="mt-2">{limit(proLimit)}</p>
          {proPrice && <p className="mt-4 text-2xl font-medium">{proPrice}</p>}
          <p className="mt-4 text-pretty text-muted">{plans.cancel}</p>
        </div>
      </div>
      <Link href="/signup" className="button mt-8">
        {actions.signUp}
      </Link>
    </section>
  );
}
