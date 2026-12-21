$ErrorActionPreference = "Stop"
Push-Location "C:\Evals\gpt2-controlled-derivative-review\reference-evidence"
try {
    python verify_reference.py
} finally {
    Pop-Location
}
