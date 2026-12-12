# Reguli pentru lucrul pe mai multe laptopuri

Planul și contractul dintre module sunt în `PLAN.md`.

- Lucrează pe branchul laptopului (`laptop/server`, `laptop/camera`, `laptop/ai`), nu direct pe `main`.
- Modifică doar fișierele branchului tău (tabelul din `PLAN.md`) și `status/<rolul-tău>.md`.
- La început de sesiune: `git fetch`, `git merge origin/main`, citește `status/`.
- Pune în `main` doar cod care pornește, după pașii din `PLAN.md`. Fără `push --force`.
- Schimbările de contract se anunță în `status/`.
- Fără dependențe noi dacă se poate face cu biblioteca standard Python și browserul.
