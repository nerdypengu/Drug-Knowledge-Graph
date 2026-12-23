# 3-Layer Cross-Border Portability Validation (Indonesia K24 <-> US openFDA)
- **Portability checks passed:** **3/3**
- **Architecture:** Layer 1 (`data/polypharmacy.rl` DrugBank KG) + Layer 2 (Portable `patient_id.rl`) + Layer 3 (`ID` Apotek K24 / `US` `data/formularies/us_fda.rl`)

| Scenario | Country | Portable File Size | Unavailable Locally | Recommended 1-Swap | Local Sample Product | Risk Reduction |
| :--- | :---: | ---: | :--- | :--- | :--- | ---: |
| P1_ID_vs_US_Preference | ID | 60.0 KB | None | Simvastatin -> Atorvastatin | Atorvastatin Dipa 10mg (1 Strip Isi 10 Kaplet) — Rp 1.477 per Tablet [InStock] | 45.1% |
| P1_ID_vs_US_Preference | US | 60.0 KB | None | Omeprazole -> Dexlansoprazole | DEXILANT (DEXLANSOPRAZOLE 30MG | ORAL) — FDA Prescription (NDA022287) | 50.3% |
| P2_ID_to_US_Etoricoxib | ID | 56.0 KB | None | Keep current regimen | - | 0.0% |
| P2_ID_to_US_Etoricoxib | US | 56.0 KB | Etoricoxib | Etoricoxib -> Celecoxib | CELEBREX (CELECOXIB 200MG | ORAL) — FDA Prescription (NDA021156) | 51.4% |
| P3_US_to_ID_Dexlansoprazole | ID | 56.0 KB | Dexlansoprazole | Dexlansoprazole -> Esomeprazole | Esomeprazole Etercon 20mg Tablet (1 Strip Isi 10 Tablet) — Rp 11.470 per Tablet [InStock] | 44.5% |
| P3_US_to_ID_Dexlansoprazole | US | 56.0 KB | None | Simvastatin -> Lovastatin | LOVASTATIN (LOVASTATIN 20MG | ORAL) — FDA Prescription (ANDA075300) | 60.0% |
