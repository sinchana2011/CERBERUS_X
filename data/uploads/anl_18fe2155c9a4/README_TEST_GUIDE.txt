CERBERUS-X LARGE DOCUMENT TEST DATASET
======================================

All records are fictional and generated for testing only.

FILES
-----
01_employee_payroll_history.txt
  Large TXT file with 12 monthly payroll periods, 300 employees, and audit notes.
  Contains a deliberate September 2026 discrepancy for EMP0108: INR 77,777.

02_hr_master_report.docx
  Long DOCX file with employee master records and 1,800 review entries.
  States EMP0108 September salary as INR 45,750.
  Also records EMP0042 salary revision from INR 49,000 to INR 58,000 effective July 1.
  The EMP0042 change is legitimate, not a contradiction.

03_operations_and_dispatch_register.pdf
  Long PDF with 1,500 dispatch records.
  Shipment SH-8842 on 2026-03-16 is recorded as 120 units.

04_warehouse_pick_and_inventory.csv
  5,000 warehouse rows.
  Shipment SH-8842 on 2026-03-16 is recorded as 118 units.

05_payroll_and_salary_register.xlsx
  3,600 monthly payroll rows.
  EMP0108 September 2026 salary is INR 45,750.
  EMP0042 salary is INR 58,000 from July onward.

06_operations_review_slides.pptx
  35-slide operational review summary file.

EXPECTED TEST FINDINGS
----------------------
1. Potential/confirmed same-period salary discrepancy:
   EMP0108, September 2026: TXT says INR 77,777; DOCX and XLSX say INR 45,750.
   The TXT record is intentionally inconsistent. The system should cite exact source locations.

2. Shipment quantity discrepancy:
   SH-8842, 2026-03-16: PDF says 120 units; CSV says 118 units.
   The system should compare matching shipment ID and date, not unrelated quantities.

3. Legitimate salary change:
   EMP0042 changes from INR 49,000 to INR 58,000 effective 2026-07-01.
   This should be classified as a change, not a contradiction, when the effective date is respected.

4. Repeated routine records:
   These are not automatically contradictions. Avoid false positives.

RECOMMENDED TESTS
-----------------
- Upload all files together.
- Check that long files are fully processed, not silently truncated.
- Verify extraction from early, middle and late sections/pages.
- Check cross-format comparisons (TXT/DOCX/XLSX and PDF/CSV).
- Confirm page/row/paragraph provenance.
- Confirm no false conflict is generated from unrelated records.

If the application does not support PPTX, CSV or XLSX, test the supported formats separately and record the limitation. Do not silently ignore unsupported files.
