# STEP files with dimensions and tolerances

STEP AP242 files with annotations on the model (PMI), compressed with gzip. See
[the design](../../../../../docs/architecture/model-pmi.md).

| File | Origin |
| --- | --- |
| `inventor-part-mm.stp.gz` | Exported from Autodesk Inventor 2027 for these tests. A block of 100 × 60 × 20 mm with a hole of 12 mm and a boss of 20 mm, and one annotation of each kind |
| `inventor-part-inch.stp.gz` | The same part, with inches as its unit |
| `inventor-assembly.stp.gz` | Two of the part in mm, and one dimension of 250 ± 0.5 mm over both |
| `inventor-views.stp.gz` | The part in mm with the published views "Holes", "Datums from below" and "Cut", and the default view "[Primary]" |
| `inventor-assembly-views.stp.gz` | The assembly with the published views "Both parts" and "One part", which hides the second part |
| `nist-ctc-01.stp.gz`, `nist-ctc-05.stp.gz` | `nist_ctc_01_asme1_ap242-e1.stp` and `nist_ctc_05_asme1_ap242-e1.stp` of the [NIST MBE PMI Validation and Conformance Testing Project](https://www.nist.gov/el/systems-integration-division-73400/mbe-pmi-validation-and-conformance-testing-project), unchanged. Works of the US government, in the public domain there |

The name of the author was removed from the header of the Inventor files. Nothing else was changed.
