# Third-party notices

The code is under the [MIT license](LICENSE). The names of codes in
`r6/data/code_names.sqlite3` come from the sources below, which have their own
terms.

| Source | Publisher | Version in this repository |
|---|---|---|
| [ICD-10-CM](https://www.cdc.gov/nchs/icd/icd-10-cm/files.html) | Centers for Disease Control and Prevention | fiscal year 2027 |
| [RxNorm Current Prescribable Content](https://www.nlm.nih.gov/research/umls/rxnorm/docs/prescribe.html) | National Library of Medicine | release of 2026-12-07 |
| [CVX vaccine codes](https://www2.cdc.gov/vaccines/iis/iisstandards/vaccines.asp?rpt=cvx) | Centers for Disease Control and Prevention | list last changed 2026-09-10 |

**How current they are.** The names are as of the versions above. They change
only when we ship a new file, so they do not reflect the most current data
available from the publishers. RxNorm changes every month and ICD-10-CM at
least every October.

**What we changed.** Medicines are named by a rule: a brand by its generic, a
pack by its ingredients, and a brand name alone not at all. Two CVX entries
that name no vaccine are left out. Our own plain wording is used first for
some codes.

## RxNorm

This product uses publicly available data courtesy of the U.S. National
Library of Medicine (NLM), National Institutes of Health, Department of Health
and Human Services; NLM is not responsible for the product and does not
endorse or recommend this or any other product.

Only names that NLM created (`SAB=RXNORM`) are included. We rely on NLM's
statement that the Current Prescribable Content needs no licence.

## ICD-10-CM and CVX

Neither download page states terms for the files. We rely on the
[CDC's general statement](https://www.cdc.gov/other/agencymaterials.html) that
most of the information on its websites is in the public domain. The World
Health Organization owns and publishes ICD-10, from which ICD-10-CM is
derived. The CDC does not endorse this product.

A record coded in the WHO's ICD-10 gets the ICD-10-CM name for the same code.
No WHO file is used.

## Not in the file

SNOMED CT and LOINC, because of their licences.
