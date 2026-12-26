import type { Fact, Insight } from "@/lib/api";
import { Time } from "./time";

const measure = ({ value, unit }: Fact) => (unit ? `${value} ${unit}` : value);

export function Report({ insight }: { insight: Insight }) {
  const { snapshot, report, notice } = insight;
  return (
    <>
      <p className="mt-2 text-sm text-muted">
        Source:{" "}
        <a href={snapshot.source_url} className="link" rel="noreferrer">
          {snapshot.source_name}
        </a>
        . Fetched <Time at={snapshot.fetched_at} />.
      </p>
      {notice && <p className="text-sm text-muted">{notice}</p>}
      <p className="mt-6 whitespace-pre-wrap">{report.summary}</p>
      <ul className="mt-6 flex flex-col gap-6">
        {report.findings.map((finding, index) => (
          <li key={index}>
            <h2>{finding.title}</h2>
            <p className="mt-1 whitespace-pre-wrap">{finding.detail}</p>
            <dl className="mt-2 border-l-2 border-accent pl-3 text-sm">
              {snapshot.facts
                .filter((fact) => finding.evidence.includes(fact.key))
                .map((fact) => (
                  <div key={fact.key} className="flex flex-wrap gap-x-2">
                    <dt className="text-muted">{fact.label}</dt>
                    <dd>{measure(fact)}</dd>
                  </div>
                ))}
            </dl>
          </li>
        ))}
      </ul>
      <details className="mt-6">
        <summary className="min-h-11 cursor-pointer content-center text-accent">All data</summary>
        <table className="w-full text-left text-sm">
          <tbody>
            {snapshot.facts.map((fact) => (
              <tr key={fact.key} className="border-b border-border">
                <th scope="row" className="py-2 pr-4 font-normal text-muted">
                  {fact.label}
                </th>
                <td className="py-2">{measure(fact)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </>
  );
}
