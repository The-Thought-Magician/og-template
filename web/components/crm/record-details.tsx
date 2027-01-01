"use client";

import { Fragment } from "react";
import { type CrmCellOut } from "@/lib/api";
import { detailOf } from "@/lib/crm-record";

// The links of a record and its people are shown in their own section, so their cells are left out here.
const LEFT_OUT = ["link", "person", "file"];

/** The fields of a record, as a list: an email, phone, site or link is a link, and money and days are in words. */
export function RecordDetails({ cells, currency }: { cells: CrmCellOut[]; currency: string }) {
  const shown = cells.filter((cell) => !LEFT_OUT.includes(cell.kind));
  return (
    <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-[minmax(0,12rem)_1fr]">
      {shown.map((cell) => {
        const detail = detailOf(cell, currency);
        return (
          <Fragment key={cell.column_id}>
            {/* Each label and value is one line high, so a row of the list is the same height from top to bottom. */}
            <dt className="flex min-h-6 items-center text-muted">{detail.label}</dt>
            <dd className="flex min-h-6 flex-wrap items-center break-words">
              {detail.href ? (
                <a href={detail.href} rel="noreferrer" className="link">
                  {detail.text}
                </a>
              ) : (
                detail.text
              )}
            </dd>
          </Fragment>
        );
      })}
    </dl>
  );
}
