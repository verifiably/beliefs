import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { parse, stringify } from "yaml";
import { SuccessionViolation, compileProfile, parseBaseContract, parseDomainContract } from "../src/index.js";

const read = (relative: string): string => readFileSync(new URL(`../../${relative}`, import.meta.url), "utf-8");
const oracle = JSON.parse(read("fixtures/candidate-contracts.json"));

// biome-ignore lint/suspicious/noExplicitAny: normative documents are deliberately mutated in these tests
type Document = Record<string, any>;
const GENERAL_PATH = "domains/general/DOMAIN.yaml";
const GENERAL_HISTORY =
  "domains/general/history/cd89bb6dbf4d28a13b04ca89ddd35d9a4da83bace06e8265ee60048fd0dec48f/DOMAIN.yaml";
function parseGeneral(base: ReturnType<typeof parseBaseContract>) {
  const predecessor = parseDomainContract(read(GENERAL_HISTORY), GENERAL_HISTORY, base);
  return parseDomainContract(read(GENERAL_PATH), GENERAL_PATH, base, predecessor);
}

function derivedGeneral(
  base: ReturnType<typeof parseBaseContract>,
  paths: readonly string[],
  mutate?: (document: Document) => void,
) {
  const predecessor = parseGeneral(base);
  const document = parse(read(GENERAL_PATH)) as Document;
  for (const path of paths) {
    const { rows } = parse(read(path)) as Document;
    for (const [table, added] of Object.entries(rows)) {
      document[table] ??= {};
      for (const [key, entry] of Object.entries(added as object)) {
        if (key in document[table]) throw new Error(`collision: ${table}.${key}`);
        document[table][key] = entry;
      }
    }
  }
  document.version += 1;
  document.lineage = { successor: predecessor.contentIdentity };
  document.defining_source = { id: oracle.general_successor.source_id };
  mutate?.(document);
  return {
    predecessor,
    contract: () => parseDomainContract(stringify(document), "<candidate general successor>", base, predecessor),
  };
}

describe("unshipped candidate contracts", () => {
  const base = parseBaseContract(read("contracts/science/CONTRACT.yaml"), "<base>");

  it("static geneses parse to the pinned identities", () => {
    for (const row of oracle.static) {
      expect(parseDomainContract(read(row.contract_path), row.contract_path, base).contentIdentity).toBe(
        row.contract_identity,
      );
    }
  });

  it("the successor derived from the shipped general document has the pinned identity", () => {
    const { predecessor, contract } = derivedGeneral(base, [oracle.general_successor.fragment_path]);
    expect(predecessor.contentIdentity).toBe(oracle.general_successor.predecessor_identity);
    expect(contract().contentIdentity).toBe(oracle.general_successor.contract_identity);
  });

  it("compiles the ordered excess-change successor with its own pin", () => {
    const pin = oracle.general_excess_successor;
    expect(pin.fragment_paths).toEqual([
      "fixtures/contracts/candidates/fragments/general-event-locked.yaml",
      "fixtures/contracts/candidates/fragments/general-event-locked-excess.yaml",
    ]);
    const { predecessor, contract } = derivedGeneral(base, pin.fragment_paths);
    const current = contract();
    expect(predecessor.contentIdentity).toBe(pin.predecessor_identity);
    expect(current.definingSource?.id).toBe(pin.source_id);
    expect(current.contentIdentity).toBe(pin.contract_identity);
    compileProfile(base, [current]);
  });

  it("rejects a repeated excess-change fragment", () => {
    const paths = oracle.general_excess_successor.fragment_paths;
    expect(() => derivedGeneral(base, [...paths, paths[1]])).toThrow("collision: templates.event-locked-excess-change");
  });

  it("dropping an existing general row refuses succession", () => {
    const { contract } = derivedGeneral(base, [oracle.general_successor.fragment_path], (document) =>
      Reflect.deleteProperty(document.designs, "independent-groups"),
    );
    expect(contract).toThrow(SuccessionViolation);
  });
});
