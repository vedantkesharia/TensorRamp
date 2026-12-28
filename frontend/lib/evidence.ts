import { readFileSync } from "node:fs";
import path from "node:path";
import type { components } from "./api-types";

export type EvidenceRecord = components["schemas"]["Evidence"];

/** The same recorded file that the console API serves. Read when the page is built, so the landing page needs no database. */
export function evidence(): (id: string) => EvidenceRecord {
  const file = path.join(/* turbopackIgnore: true */ process.cwd(), "..", "backend", "tensorramp", "evidence_catalogue.json");
  const { records } = JSON.parse(readFileSync(file, "utf8")) as { records: EvidenceRecord[] };
  return (id) => {
    const found = records.find((record) => record.id === id);
    if (!found) throw new Error(`No evidence record ${id}`);
    return found;
  };
}

export function fact(record: EvidenceRecord, label: string) {
  const found = record.facts.find((item) => item.label === label);
  if (!found) throw new Error(`No fact "${label}" in ${record.id}`);
  return found;
}
