Put the public state BEAD final-proposal project files here (not committed to the repo):

- TX_fp_deployment_projects.csv  (Texas Comptroller, Broadband Development Office BEAD page:
  the deployment projects file from "Additional files (ZIP)" in the Final Proposal section,
  or "Deployment Projects (XLSX)" under Post Award Change Approved, saved as TX_fp_deployment_projects.xlsx)
- NE_fp_deployment_projects.csv  (Nebraska Broadband Office, NBEAD Final Proposal page, Exhibit B: Deployment Projects)

If you use the Excel file for Texas, change the file name in config.yaml to .xlsx.

Then run: python generate_sim.py
