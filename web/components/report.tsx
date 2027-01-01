import type { Fact, Insight } from "@/lib/api";
import { Time } from "./time";

// More numbers than this beside one finding hide the point it makes.
const SHOWN = 4;
// A figure is plain text, not accent: the accent is for the one thing to press.
const FIGURE = "text-base font-medium tabular-nums";

const measure = ({ value, unit }: Fact) => (unit ? `${value} ${unit}` : value);

function Evidence({ facts }: { facts: Fact[] }) {
  return (
    <dl className="flex flex-col gap-3">
      {facts.map((fact) => (
        <div key={fact.key} className="flex flex-col gap-1">
          <dt className="text-sm text-muted">{fact.label}</dt>
          <dd className={FIGURE}>{measure(fact)}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Finding({ title, detail, evidence }: { title: string; detail: string; evidence: Fact[] }) {
  return (
    <li className="p-4 md:grid md:grid-cols-[2fr_1fr] md:gap-6">
      <div>
        <h3>{title}</h3>
        <p className="mt-1 whitespace-pre-wrap">{detail}</p>
      </div>
      {evidence.length > 0 && (
        <div className="mt-4 md:mt-0">
          <Evidence facts={evidence.slice(0, SHOWN)} />
          {evidence.length > SHOWN && (
            <details className="mt-2">
              <summary className="min-h-11 cursor-pointer content-center text-sm text-muted">{evidence.length - SHOWN} more</summary>
              <Evidence facts={evidence.slice(SHOWN)} />
            </details>
          )}
        </div>
      )}
    </li>
  );
}

export function Report({ insight }: { insight: Insight }) {
  const { snapshot, report, notice } = insight;
  return (
    <>
      <p className="mt-1 text-sm text-muted">
        Source:{" "}
        <a href={snapshot.source_url} className="underline underline-offset-4" rel="noreferrer">
          {snapshot.source_name}
        </a>
        . Fetched <Time at={snapshot.fetched_at} />.
      </p>
      {notice && <p className="text-sm text-muted">{notice}</p>}
      <section aria-labelledby="ai-findings" className="mt-6">
        <h2 id="ai-findings" className="text-base">
          What the AI found
        </h2>
        <p className="mt-3 max-w-prose text-lg leading-relaxed whitespace-pre-wrap">{report.summary}</p>
        <ul className="list mt-5">
          {report.findings.map((finding, index) => (
            <Finding
              key={index}
              title={finding.title}
              detail={finding.detail}
              evidence={snapshot.facts.filter((fact) => finding.evidence.includes(fact.key))}
            />
          ))}
        </ul>
      </section>
      {snapshot.highlights.length > 0 && (
        <section aria-labelledby="worked-out" className="mt-6">
          <h2 id="worked-out" className="text-base">
            Worked out from the data
          </h2>
          <dl className="mt-3 grid gap-4 sm:grid-cols-2 sm:gap-x-6">
            {snapshot.highlights.map((highlight) => (
              <div key={highlight.label} className="flex flex-col gap-1">
                <dt className="text-sm text-muted">{highlight.label}</dt>
                <dd className={FIGURE}>{highlight.value}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
      <div className="mt-6">
        <details>
          <summary className="min-h-11 cursor-pointer content-center text-muted underline underline-offset-4">All data</summary>
          <table className="w-full text-left text-sm">
            <tbody>
              {snapshot.facts.map((fact) => (
                <tr key={fact.key} className="border-b border-border last:border-0">
                  <th scope="row" className="py-2 pr-4 font-normal text-muted">
                    {fact.label}
                  </th>
                  <td className="py-2">{measure(fact)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      </div>
    </>
  );
}
