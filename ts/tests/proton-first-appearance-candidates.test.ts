import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { parse, stringify } from "yaml";
import {
  type DomainContract,
  Referent,
  buildClaim,
  claimIdentity,
  compileProfile,
  encode,
  parseBaseContract,
  parseDomainContract,
  projectClaim,
} from "../src/index.js";

const read = (p: string) => readFileSync(new URL(`../../${p}`, import.meta.url), "utf-8");
// biome-ignore lint/suspicious/noExplicitAny: contract documents composed from fixture rows
type Document = Record<string, any>;
const oracle = JSON.parse(read("fixtures/proton-first-appearance-candidates.json"));
const base = parseBaseContract(read("contracts/science/CONTRACT.yaml"), "base");

function successor(path: string, predecessor: DomainContract, fragments: string[], sourceId?: string) {
  const document = parse(read(path)) as Document;
  for (const name of fragments) {
    const { rows } = parse(read(`fixtures/contracts/candidates/fragments/${name}.yaml`)) as Document;
    for (const [table, added] of Object.entries(rows)) {
      document[table] ??= {};
      for (const [key, row] of Object.entries(added as object)) {
        if (key in document[table]) throw new Error(`collision: ${table}.${key}`);
        document[table][key] = row;
      }
    }
  }
  document.version += 1;
  document.lineage = { successor: predecessor.contentIdentity };
  if (sourceId !== undefined) document.defining_source = { id: sourceId };
  return parseDomainContract(stringify(document), `${path} successor`, base, predecessor);
}

function general() {
  const path = "domains/general/DOMAIN.yaml";
  const history =
    "domains/general/history/cd89bb6dbf4d28a13b04ca89ddd35d9a4da83bace06e8265ee60048fd0dec48f/DOMAIN.yaml";
  const shipped = parseDomainContract(read(path), path, base, parseDomainContract(read(history), history, base));
  return successor(
    path,
    shipped,
    ["general-event-locked", "general-event-locked-excess"],
    "urn:beliefs:definitions:shared-scientific-commitments",
  );
}

const TIME = "domains/si-brochure/DOMAIN.yaml";
const time = () => parseDomainContract(read(TIME), TIME, base);
const speed = () => successor(TIME, time(), ["si-brochure-speed"]);
const candidates = (): DomainContract[] =>
  oracle.candidates.map((row: Document) => parseDomainContract(read(row.contract_path), row.contract_path, base));

describe("unshipped proton and first-appearance candidates", () => {
  it("parses both geneses to the pinned identities", () => {
    expect(candidates().map((c) => [c.definingSource?.id, c.contentIdentity])).toEqual(
      oracle.candidates.map((row: Document) => [row.source_id, row.contract_identity]),
    );
  });

  it("derives the general and speed successors to the pinned identities", () => {
    expect(general().contentIdentity).toBe(oracle.general_successor_identity);
    expect(time().contentIdentity).toBe(oracle.speed_successor.predecessor_identity);
    expect(speed().contentIdentity).toBe(oracle.speed_successor.contract_identity);
  });

  it("compiles the pair with both successors and refuses without speed", () => {
    compileProfile(base, [general(), speed(), ...candidates()]);
    expect(() => compileProfile(base, [general(), time(), ...candidates()])).toThrow("si-brochure/speed");
  });

  it("rebuilds the H1 claim to the pinned projection, bytes and digest", () => {
    const { projection, canonical_bytes, digest, components } = oracle.claim;
    const roles = Object.entries(components.roles as Record<string, { sort: string; term: string }>);
    const claim = buildClaim(compileProfile(base, [general(), speed(), ...candidates()]), {
      operator: components.operator,
      form: components.form,
      polarity: components.polarity,
      layer: components.layer,
      roles: new Map(roles.map(([role, { sort, term }]) => [role, new Referent(sort, term)])),
      qualifiers: new Map(),
    });
    expect(components.qualifiers).toEqual({});
    expect(projectClaim(claim)).toEqual(projection);
    expect(new TextDecoder().decode(encode(projectClaim(claim)))).toBe(canonical_bytes);
    expect(claimIdentity(claim)).toBe(digest);
  });
});
