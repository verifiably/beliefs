# Expression microarray quality assessment

How to judge an expression microarray series before its values enter an analysis:
what the deposited matrix is, whether each column is the sample it claims to be,
which arrays are suspect, and how probe sets become genes.

| | |
|---|---|
| Maintained by | the maintainers of the `beliefs` repository; a change lands as a reviewed commit that names the dataset or publication behind it |
| Applies to | single-channel expression microarrays deposited in GEO, as a processed matrix, raw Affymetrix CEL files, or both |
| Exercised on | Affymetrix HG-U133 Plus 2.0 (GPL570): GSE14519, GSE16791, GSE19554, GSE19784, GSE24080, GSE26760, GSE57317, GSE5900, GSE68871. Affymetrix HG-U133A (GPL96): GSE13591, GSE6477, GSE6691. Coverage only: HuGene 1.0 ST (GPL6244), HuEx 1.0 ST (GPL5175), Clariom D (GPL25401) |
| Samples | myeloma, its precursor conditions and healthy donors |

Numbers below come from those series. A threshold or range observed on GPL570 is a
starting point on another platform, not a rule. Two-colour arrays (log-ratios
against a reference) need a different pipeline and are outside this guide.

## Raw files or the deposit

Most checks run on either input; some need the CEL files. Decide early which you
have, because it bounds what you can claim.

| Check | Deposited matrix | Raw CEL files |
|---|---|---|
| Processing state of the deposit (§1) | yes | — |
| Scale and per-array distribution summaries (§4) | yes | yes |
| Relative log expression (RLE) and within-gene extremes (§4) | yes | yes |
| Duplicate and near-duplicate profiles (§3) | yes | yes |
| Sample identity against the deposit (§3) | — | yes, with the deposit |
| Chip type, grid and scan date from the header (§4) | — | yes |
| Present calls, raw perfect-match intensity (§4) | — | yes |
| 3′/5′ ratios of control probe sets (§4) | only if the deposit kept the `AFFX-` rows | yes |
| Uniform re-summarization and custom CDFs (§5) | — | yes |
| Probe-set annotation and gene collapse (§2) | yes | yes |

## 1. What did the depositor do?

The GEO series record states the processing under "Data processing", often loosely.
Verify it from the matrix. Three common states:

- **Globally scaled (MAS5).** Each array is scaled to a target trimmed mean, with no
  quantile normalization. Upper quantiles then agree across arrays and lower ones
  do not: on GSE24080's deposit (559 arrays), the cross-array SD of each array's 25th
  percentile was 0.336 log₂ against 0.106 for its 75th. The feature mean–SD
  relation is strongly negative, because low intensities near background are
  inflated on the log scale: Spearman ρ(mean, SD) = −0.67 there.
- **Quantile normalized (RMA, GCRMA, many vendor pipelines).** Every array has the
  same empirical distribution, so `SD(q25) = SD(median) = SD(q75) = 0` up to
  rounding. This identifies quantile normalization, not which summarization ran.
  A GCRMA deposit also shows a floor: most low-intensity probe sets sit near
  log₂ 2 (GSE19784's Partek GCRMA deposit).
- **Linear, unlogged intensities.** Values run to thousands, and the mean–SD relation
  is strongly positive. Log-transform once, and record that you did.

Treat the mean–SD slope as a descriptive signature of the processing, not a pass or
fail gate. A matrix already collapsed to genes by the depositor carries the
depositor's mapping; record which.

## 2. From probe sets to genes

Microarray values are per probe set. Every analysis has to map probe sets to genes,
and the choices move results.

- **Use the platform annotation table.** GEO's `GPLnnn` annotation or the
  Bioconductor platform package maps probe-set IDs to gene identifiers. Probe-set
  IDs cannot be parsed for gene identity: across GPL570's 45,573 pairs of probe sets
  annotated to the same gene, none share a numeric stem, and fewer than 1% have
  adjacent stems.
- **Read the suffix.** On Affymetrix 3′ arrays, `_at` probes match one target;
  `_s_at` probes are shared by several transcripts of one gene or close paralogs;
  `_x_at` probe sets contain probes that cross-hybridize to similar sequences
  (immunoglobulin loci, `HBA1`/`HBA2`, HLA, histones); `_a_at` probes recognize
  alternative transcripts. In GSE24080, the 20 most correlated pairs among the 1,000
  most variable probe sets were all the same gene measured twice or the overlapping
  immunoglobulin heavy-chain locus, led by a six-member `_x_at` clique for
  `HBA2///HBA1`. Correlation alone cannot tell such a clique from a real co-regulated
  module; the annotation can.
- **Multi-gene probe sets.** NetAffx annotations join several genes with `" /// "`.
  On GPL570, 2,214 of 54,675 probe sets (4%) carry more than one gene and 9,557
  (17%) carry none. Split them deliberately or drop them from gene-level inference;
  either way, record which.
- **Several probe sets per gene.** About half of GPL570's mapped genes have two or
  more probe sets. The median correlation among one gene's stock probe sets was only
  0.27 in both GSE57317 and GSE19784, so a per-sample median averages signals that
  often disagree. Median collapse is the common default; a representative-probe-set
  choice (Jetset) or `collapseRows` are alternatives, and all need the annotation.
- **Pin one symbol source per platform.** GPL570's `.soft` and `.annot` files label
  the same probe sets differently: through one lookup they gave 19,062 and 19,463
  symbols, and 5,775 probe sets differed. Mixing sources across series of one
  platform makes gene universes differ for no biological reason. Map through stable
  gene IDs (Ensembl or Entrez); symbols drift (`MARCH1` → `MARCHF1`) and are for
  display.
- **Custom CDFs need raw files.** Re-mapped definitions (Brainarray, by Ensembl gene)
  regroup probes against current gene models. On GPL570 the v25 Ensembl CDF traded
  2,700–2,800 stock symbols for 1,900–2,250 others, many of them lncRNAs, and its
  effect on results concentrated in genes with several stock probe sets. The
  original CDF reproduces what earlier publications used; the re-mapped one tracks
  current annotation. Choose per analysis and say which.

## 3. Is each column the sample it claims to be?

Six of the twelve series above failed a first identity check, and none of the
failures is visible in the deposited matrix alone. A method-matched recheck settled
two (GSE24080, GSE6477). Two put the disagreement in the deposited matrix's column
labels (GSE13591, GSE19554). Two remain partly unresolved (GSE5900, GSE68871).

- **With CEL files, rank-match every array against every deposited column.** Summarize
  the CELs, then for each array compute Spearman ρ against all deposited columns over
  the few thousand most variable probe sets. Each array should best-match its own
  column, uniquely. Record the margin over the runner-up as well as the match.
- **Match the deposit's method.** Recompute the depositor's own summarization from
  the CELs and match against that. GSE24080's CELs recomputed with MAS5 matched their
  deposited MAS5 columns uniquely, at ρ ≥ 0.999998 for all 554 analysed arrays. RMA
  profiles of the same CELs matched against that MAS5 deposit gave 287–304 of 554
  arrays a best match in someone else's column: cross-method matching can report
  hundreds of false label errors. Across methods it can still work: against
  GSE19784's GCRMA deposit, RMA profiles identified all 328 arrays, with self-match
  ρ from 0.71 to 0.97. Treat a cross-method mismatch as unresolved until a
  method-matched check settles it.
- **Failure patterns seen.**
  - *Cross-method mismatches that a method-matched check settled.* GSE24080, above.
    GSE6477: RMA left four arrays failing the reverse match and six best-matching
    another column under Brainarray; MAS5, the deposit's method, matched all 162 CELs
    to their own columns in both directions.
  - *Disagreement in the deposited labels.* GSE13591: a rotation of 51 columns by
    one, GSM341957 matching the next column at ρ = 0.99997 and its own at 0.83. An
    earlier GEO deposit of the same arrays (GSE6401) traced 43 of the 51 to their
    original accessions, placing the error in the later deposit's column labels.
    GSE19554: a contiguous block of 27 of 59 arrays best-matches other deposited
    columns, with 57 distinct best matches for 59 arrays, so it is not a clean shift;
    each CEL's internal keys agree with its own GEO title, and the clinical label of
    each conflicting profile remains unsettled.
  - *Partly unresolved.* GSE5900: RMA profiles of nine arrays failed against the
    deposit. MAS5 on five of them reproduced three, left one self-matching, and left
    GSM137206 best-matching another column (ρ 0.825 against 0.769 for its own).
    Perfect-match probe medians favour its own column over the 1,000 or 2,500 most
    variable probe sets and the other column over 5,000. The other four were not
    rechecked. GSE68871 (GCRMA deposit): one of 118 arrays, GSM1684827, best-matched
    another sample's column under stock RMA by ρ 0.0012, though its header, the
    reverse comparison and two other profile definitions all supported its own
    label; no method-matched check was run.
  - *Values that do not reproduce.* GSE57317, GSM1379438: the array matches its own
    column, but 23% of probe sets differed more than twofold from a recomputation.

  To adjudicate, read the CEL header's sample and experiment names, and look for an
  earlier GEO deposit of the same arrays that links accessions explicitly.
- **When identity fails, do not switch to the raw files on trust.** Keep the deposit,
  or resolve the mapping with evidence, and record which.
- **Look for duplicate profiles, within and across series.** GSE19784 holds two pairs
  of samples with different clinical records whose deposited profiles correlate at
  ρ = 0.982 and 0.942, against a median between-sample ρ of 0.59. GEO cannot say
  whether they are repeat hybridizations of one specimen. A screen across series
  found one GSE24080 array close to arrays in GSE5900 (ρ ≈ 0.93–0.94). Such pairs
  need a decision before a meta-analysis counts them as independent patients.
- **Cross-check the sample annotations.** GEO's per-sample `characteristics_ch1`
  fields are filled in inconsistently. Treat them as best-effort metadata and check
  them against the publication's cohort table or supplement where one exists.

## 4. Which arrays are suspect?

Judge arrays by several per-array measures together; no single one settles quality.

| Measure | Needs | Observed on GPL570 | Read it as |
|---|---|---|---|
| Chip type and grid in the CEL header | CEL | all `HG-U133_Plus_2`, 1164 × 1164 | a mismatch means the wrong platform or a corrupt file |
| MAS5 present-call rate | CEL | 23.0–42.6% (GSE57317, median 34.0%); 19.5–42.0% (GSE19784, median 32.9%) | the lowest arrays deserve a look; tissue sets the typical level |
| Median raw log₂(PM + 1) and its IQR | CEL | medians 5.8–9.0 (GSE19784) | a low outlier often pairs with low present calls |
| Per-array RLE median and IQR | either | see below | offset and spread against the cohort's per-gene median |
| Within-gene extremes owned by the array | either | in GSE19784, GSM494136 owned the most in the GCRMA deposit and in Brainarray RMA | count genes where this array is ≥ 4 SD from the gene's mean |
| Self-identity ρ (§3) | CEL and deposit | GSM494136 also had the weakest | weak identity and poor quality travel together |
| Scan date | CEL | GSE19784: 37 days, the largest same-day group 19 arrays | a batch variable to check against biology |
| 3′/5′ ratio of control probe sets (`AFFX-` actin, GAPDH) | CEL, or a deposit that kept those rows | not measured on these series | a rule of thumb on linear intensities: 1–3 is usual, above 5 suggests degraded RNA. On a log₂ deposit, take the difference of the two values: about 0–1.6 is usual, above 2.3 suggests degradation |

Relative log expression (Gandolfo & Speed 2018): subtract each gene's median across
arrays; an array's RLE median measures its offset and its IQR its spread. It assumes
most genes do not differ by the biology of interest. Its reading depends on the
processing:

- On GSE57317's MAS5 deposit, array RLE medians ranged from −0.58 to 0.54 log₂ with a
  median RLE IQR of 1.03; RMA from the same CELs narrowed these to −0.09 to 0.06
  and 0.48.
- On GSE19784's GCRMA deposit, RLE IQRs were half those under RMA (0.24 against
  0.49), because GCRMA shrinks background. Array offsets and spreads can disagree
  about the same array.
- In the RMA runs on GSE19784, the number of extreme genes an array owned correlated
  with its RLE IQR (Spearman 0.55–0.59), so the two corroborate each other.

Count within-gene extremes per array, not per cohort. The cohort-wide count of genes
with some sample ≥ 4 SD from the mean depends on the deposit's method and on cohort
size: RMA had more such genes than GSE57317's MAS5 deposit (986 against 396), and
fewer than GSE19784's GCRMA deposit (4,603 against 10,083, mostly at GCRMA's floor).
It is not evidence for or against a method, and percentages are not comparable
across cohorts of different size.

Matrix-level views from `arrayQualityMetrics` (Kauffmann et al. 2009) carry over to a
deposit without CELs: between-array distances, per-array quantile boxplots, RLE, and
MA-plot dependence. Flag arrays that more than one view picks out. A sample with low
connectivity to the cohort (Oldham et al. 2012) may be a rare subtype rather than a
failure: check whether the low-connectivity samples correlate with each other.
Flagging is not removing. A flagged array stays in the record with its measures, and
an analysis that excludes it reports the result with and without it.

## 5. Re-summarizing from CEL files

- **The deposit is the largest source of difference.** Moving from a deposited matrix
  to uniform RMA changed per-cohort association rankings far more than the CDF
  did: the p-value rank correlation was 0.39–0.49 across phenotypes in GSE57317 (MAS5
  deposit) and GSE19784 (GCRMA deposit), against 0.74–0.80 between stock and
  Brainarray RMA. Uniform summarization removes that source of between-series
  heterogeneity in a meta-analysis; it does not by itself show which version
  predicts better, and more significant genes in one cohort are not evidence of
  better measurement.
- **Summarization scope matters when the archive is mixed.** RMA over GSE19784's 282
  analysed arrays, its 320 deposited arrays, or all 328 gave nearly the same fits
  (rank ρ ≥ 0.995); that archive is one disease. GSE6691's archive adds 31
  Waldenström macroglobulinemia and CLL arrays to 25 myeloma and healthy samples;
  fitting all 56 moved values by a median 0.36 log₂ and gene ranks to ρ = 0.96.
  Quantile normalization assumes the arrays share a distribution, so fit over arrays
  of comparable tissue and state.
- **Record the exact inputs.** The CEL archive digest, the CDF or annotation package
  and its version, the summarization parameters, the arrays in the fit, and the
  symbol source, so the matrix can be rebuilt.
- **Whole-transcript arrays.** The `affy` reader with Brainarray v25 CDFs read
  GPL6244, GPL5175 and GPL25401 CELs without failure, but these were measured for
  coverage only. Between 2% (GPL6244) and 26% (GPL25401) of non-control features
  ended without a gene symbol, mostly because the pinned GRCh38 lookup gives their
  Ensembl gene a blank symbol (442 of 478 on GPL6244, 11,356 of 12,128 on GPL25401);
  the rest are Ensembl IDs missing from that lookup.

## 6. Quantile normalization's assumption

Quantile normalization is standard and not a bug. It assumes most genes do not shift
globally between samples. That fails for strong composition shifts, tumour against
normal, or mixed tissues, where real differences in distribution are removed
(Hicks & Irizarry 2015 test for this). Signs worth investigating: identical
per-array histograms in a heterogeneous cohort, compressed effect sizes in a
disease-against-healthy contrast, and principal components that follow scan date
more than biology. With raw files, rerun a controlled pipeline and compare the
primary contrast; without them, state the depositor's normalization as a limitation.

## 7. Across cohorts and platforms

Scales of different platforms and pipelines are not comparable. Choose and state one
strategy before pooling: per-cohort models with aggregated statistics (the usual
choice), within-sample rank normalization before pooling (conservative, loses
magnitude), or latent-factor harmonization such as `sva` (assumption-heavy). Map
every cohort to the same gene identifiers first. Mixing strategies within one
analysis is rarely defensible.

## Stop and resolve before going on

- The platform or platform variant is unknown, or differs across arrays of a series.
- No probe annotation is available for the platform or the CDF in use.
- Sample identity fails or is ambiguous and the analysis would use the raw files.
- Duplicate profiles would be counted as independent samples.
- Two-colour log-ratios are being treated as single-channel intensities.
- A quantile-normalized fit spans biologically different tissues.

## References

- Dai M et al. (2005). Evolving gene/transcript definitions significantly alter the
  interpretation of GeneChip data. *Nucleic Acids Res.* PMID 16284200.
- Gandolfo LC, Speed TP (2018). RLE plots: visualizing unwanted variation in high
  dimensional data. *PLoS One.* PMID 29401521.
- Hicks SC, Irizarry RA (2015). quantro: a data-driven approach to guide the choice
  of an appropriate normalization method. *Genome Biol.* PMID 26040460.
- Irizarry RA et al. (2003). Exploration, normalization, and summaries of high
  density oligonucleotide array probe level data. *Biostatistics.* PMID 12925520.
- Kauffmann A, Gentleman R, Huber W (2009). arrayQualityMetrics — a bioconductor
  package for quality assessment of microarray data. *Bioinformatics.* PMID 19106121.
- Kauffmann A, Huber W (2010). Microarray data quality control improves the detection
  of differentially expressed genes. *Genomics.* PMID 20079422.
- Li Q et al. (2011). Jetset: selecting the optimal microarray probe set to represent
  a gene. *BMC Bioinformatics.* PMID 22172014.
- Miller JA et al. (2011). Strategies for aggregating gene expression data: the
  collapseRows R function. *BMC Bioinformatics.* PMID 21816037.
- Oldham MC, Langfelder P, Horvath S (2012). Network methods for describing sample
  relationships in genomic datasets: application to Huntington's disease. *BMC Syst
  Biol.* PMID 22691535.
- Sandberg R, Larsson O (2007). Improved precision and accuracy for microarrays using
  updated probe set definitions. *BMC Bioinformatics.* PMID 17288599.
