# Label-free exploration

How to look at measurements before anyone's categories shape what you see, then bring
the categories in and compare: what to set aside, what cannot be set aside, when to
freeze, and what to record.

| | |
|---|---|
| Maintained by | the maintainers of the `beliefs` repository; a change lands as a reviewed commit that names the dataset or publication behind it |
| Applies to | exploratory work on a matrix of measurements by units, where names, classes or annotations exist for the rows or columns |
| Exercised on | one expression microarray series, GSE24080 (GPL570, 559 arrays); see [the worked example](#6-worked-example) |

In the terms of science's
[research stages](https://github.com/verifiably/science/blob/main/docs/research-stages.md),
this is one way to work within Explore, and what it turns up can feed a Sketch. It is
optional. It adds no stage, no required order and no evidence grade: a pattern found
without labels is a lead, exactly like one found with them. Real work goes back and
forth between the two passes.

## 1. What to set aside, and what stays

A **label** is a category or name that a person, a program or a model assigned. The
aim of the first pass is to keep labels out of the choices that decide what stands out.

| Set aside for the first pass | Why |
|---|---|
| Feature names: gene symbols, pathway or gene-set membership | a familiar name draws attention and supplies a story |
| Unit classes: diagnosis, subtype, cell type, responder status, cluster names from a paper | the eye finds the split it was told about |
| Labels from software or an AI agent: automated cell-type calls, a model's name for a cluster | an assigned label is a label, whoever assigned it |
| Hints: sample names, file names, column order, color legends | they often carry the class |

Setting labels aside does not make a look free of models. These stay, and the account
of the look should name them:

- **What was measured and how it was summarized.** A platform's features were designed
  from earlier knowledge, and the values arrive already summarized and normalized.
- **Your own choices.** The scale, the filter, the number of features kept, the
  similarity measure, the decomposition and the number of clusters each assume
  something about what matters.
- **What the analyst already knows.** A person may recognize a pattern, and an AI
  agent may have met the dataset in training. Masked names reduce cues; they do not
  undo earlier exposure.

Say "without assigned labels, given these choices", not "unbiased".

Quality checks come first and need some of the metadata. Batch, scan date and array
type describe how a value was made: open them when a check needs them, and say so. See
[microarray-qa](../microarray-qa/guide.md) for expression arrays.

## 2. First pass: measurements, then latent structure

1. **Confirm that the data are open to you.** A look without labels is still a look,
   and it exposes the units it reads. Leave reserved units alone. If this is your only
   dataset, decide now: split it by the true unit (patient, donor, site) before reading
   values, or record that a later test will need new data
   ([Explore](https://github.com/verifiably/science/blob/main/docs/research-stages.md#explore)).
2. **Separate labels from values.** Put the measurements in one file and the labels in
   another. Replace row and column names with arbitrary tokens, shuffle the order, and
   keep the key where the analysis does not read it. When masking is impractical, at
   least leave the label columns unread, and record that they were within reach.
3. **Write down the choices** in section 1 before computing, with the size of each list
   you will keep.
4. **Look at single features.** Spread, shape, bimodality, ties, floors, missing values.
5. **Look at relations.** Correlated pairs and groups, near-duplicates, outlying units.
6. **Look at latent structure.** A decomposition, neighbors, clusters. Cluster in the
   decomposition or the original space, never on a two-dimensional display embedding,
   which distorts distances (Chari & Pachter 2023). Vary the main choices and note which
   structure survives.
7. **Describe what stands out in the data's own terms:** "a tight group of six
   features", "a direction that splits the units in two", with its size and strength.
   Write down groups as well as the single pairs or features behind them.

## 3. Freeze, then open the labels

Fix the list of findings, with the choices and the number of candidates considered,
before opening any label. A digest of the file, or a commit, is enough. The frozen
list is what lets you say later which patterns came first, and it stays unchanged:
interpretations go in a separate file.

Open labels in steps when that helps. Platform annotation, curated gene sets and unit
classes answer different questions, and opening one need not open the others.

## 4. Second pass: compare with community models

Names, ontologies, gene sets and published subtypes are models of how a field thinks.
Bring them in as rivals to your own description, not as the answer key. Pin the source
and release of each one.

For every frozen finding, not only the ones that match, ask which of these fits:

- **An artifact of measurement.** The same thing measured twice, a shared sequence, a
  batch. Check this first.
- **A known pattern.** Agreement says the data show what the field already describes.
  It is not independent support when the community model was built from this dataset or
  from overlapping samples.
- **A known pattern with a different boundary.** Either the published classes or your
  choices may be what is off. Say what would tell them apart.
- **No match.** Keep it. This is what the first pass is for, and it disappears if only
  matching findings are reported.

Also ask the reverse: which familiar classes left no trace in the first pass, and would
your filter or scale have hidden them?

Two traps:

- **Testing a pattern on the data that suggested it.** Features compared between
  clusters that were derived from those same features will differ, whether or not the
  clusters are real (Kriegeskorte et al. 2009; Gao, Bien & Witten 2024). Report such a
  comparison as a description.
- **The wrong background for enrichment.** Compare a finding with the features that
  could have been found, those that passed the filter, and not with the whole platform.

## 5. Record the looks, and go round again

Record each batch of looking when it happens, including the batches that led nowhere:
who looked, when, the question, the datasets and units, the choices tried, how many
candidates were considered, which were abandoned, and which labels were already known or
open. The pass before the labels and the pass after them make two entries. In files,
keep this account with the task. In a world, each batch is an exposure event
([fields](../../docs/records.md#exposure-events)).

Then return to the data when the comparison gives a reason to: drop duplicated
features and decompose again, try the scale that might have hidden a known class,
follow an unmatched group. That round starts from what the labels taught you, so say
so. New labels cannot be unseen, and masking the same data again does not restore the
first view.

A lead that deserves a test goes to units nobody has looked at, with its history of
looks. Nothing in this practice decides when that should happen.

### Declaring the inputs

When a look is carried into a spec, each input's evidence mode follows the role it
plays there. science's
[authoring rules](https://github.com/verifiably/science/blob/main/docs/exposure-and-reservation.md#labels-model-outputs-and-prior-looks)
give the full set; nothing checks the contents, so the declaration has to be true.

| Input | Declare as |
|---|---|
| measured values, including a subset, unit conversion or normalization made without reference to labels or outcome | `observation` |
| anything that says which class a unit or feature belongs to, or that selects or groups them, including clusters you computed yourself | `annotation` |
| embedding coordinates, fitted scores, estimated parameters, imputed values used as quantities | `derivation` |
| values generated by a model without data | `simulation` |

A cluster assignment does not become an observation because it was found without
labels. State in the spec's assumptions where each grouping came from, and that it was
found by looking at these data, if it was.

## 6. Worked example

GSE24080 holds 559 bone-marrow plasma-cell arrays from newly diagnosed multiple myeloma,
deposited as log₂ MAS5 values for GPL570's 54,675 probe sets.

**What was set aside.** After quality summaries on the named arrays, probe-set and sample
names were replaced with arbitrary tokens and the key was held apart. Clinical fields
stayed closed until the findings were frozen.

**What was not.** The analysis still depended on these models and choices:

| Dependency | What it brings in |
|---|---|
| GPL570 probe design | which transcripts are measured, how often, and how probes are grouped into sets |
| MAS5 summarization and scaling, log₂ | the depositor's background model; inflated spread at low intensity |
| The 1,000 probe sets with the largest interquartile range | a limit on what could be found: 53,675 probe sets were not compared |
| Spearman correlation; principal components; average-linkage clusters | which relations and directions count as structure |
| Earlier looks | the program had studied this disease and this cohort before, so masking hid names but did not make the look a first one |

**First pass.** The frozen list held single findings: the 20 most variable probe sets,
the 20 most correlated of the 499,500 pairs, and the 20 largest loadings on each of ten
principal components. Ten of the 20 pairs joined the same six tokens, and those six also
led the second component. The masked report listed these entries without joining them
into a group; that happened only after the names were revealed. The masked values could
have shown the group, but not whether it was one program of co-regulated genes or one
thing measured six times.

**Second pass.** With the names revealed and the platform annotation opened, the six
were all probe sets for `HBA2///HBA1`, of the `_x_at` type whose probes cross-hybridize
to similar sequences. All 20 pairs were one gene measured twice or the overlapping
immunoglobulin heavy-chain locus.

**What the comparison changed.** It separated two things the masked values ran together:

- *Why the six agree with each other.* They measure one pair of near-identical genes.
  Read as a module of six genes, the group would have been a mistake, and only the
  annotation could show it.
- *Why they vary across the arrays.* Repeated measurement does not explain that. Two
  probe sets for a different hemoglobin gene, `HBB`, were among the same component's
  20 largest loadings, so red-cell material in the samples is a likely reason. The
  repeated probe sets inflate that component; they do not create it. This is a
  question for quality control, not a finding about myeloma.

**Going round again.** The analysis was repeated on the same arrays, masked again.
It now recorded groups of probe sets correlated at |ρ| ≥ 0.95 and kept at most two pairs
from each group. The 20 pairs covered 17 loci instead of 8, and all 20 were again one
gene measured twice or the heavy-chain locus. The six probe sets were still among the
second component's 20 largest loadings, because a cap on pairs does not change the
decomposition.

That round used no labels, but the labels had prompted it, so its account has to say
that it followed the reveal. Keeping one probe set per gene would go further and change the
components. It would also no longer be label-free, because the annotation would choose
the features.

**How it would be declared.** This analysis was kept in files, with its account beside
them; it minted no spec. Carried into one:

| Input | Mode | Why |
|---|---|---|
| the deposited expression matrix | `observation` | measured values, summarized without reference to labels |
| the GPL570 annotation table | `annotation` | it says which gene a probe set belongs to |
| clinical classes | `annotation` | they group patients; hold them apart from the matrix |
| cluster membership, used to group arrays | `annotation` | assigned by a clustering run on these same arrays |
| principal-component scores, used as values | `derivation` | computed from the matrix |

The spec's assumptions would name the annotation release, say that the clusters came
from these arrays, and point to the accounts of each look. Testing the lead would take
other patients.

## Stop and resolve before going on

- The read would touch reserved units, or it is unclear whether it would.
- Labels were opened before the findings were fixed. Continue, but do not call the
  findings label-free.
- A finding is about to be reported without the choices that produced it or the number
  of candidates considered.
- A cluster, score or model-assigned label is about to be declared an `observation`.
- A pattern is about to be called confirmed because it matches a community model, or
  because it was tested on the units that suggested it.

## References

- Chari T, Pachter L (2023). The specious art of single-cell genomics. *PLoS Comput
  Biol.* PMID 37590228.
- Gao LL, Bien J, Witten D (2024). Selective inference for hierarchical clustering.
  *J Am Stat Assoc.* PMID 38660582.
- Kriegeskorte N et al. (2009). Circular analysis in systems neuroscience: the dangers
  of double dipping. *Nat Neurosci.* PMID 19396166.
