# 7KAIH Automation

Automated daily journal submission client for `hebat.smkn1wonosobo.sch.id` (7 Kebiasaan Anak Indonesia Hebat), built with Python and scheduled via GitHub Actions.

## Quickstart

1. **Fork** this repository to your GitHub account.
2. Open **Settings > Secrets and variables > Actions** and add the repository secrets listed below.
3. Open the **Actions** tab and enable workflows, then trigger **7KAIH Daily Journal Automation** manually via **Run workflow** to verify.

## Repository Secrets

| Secret | Requirement | Description |
| :--- | :--- | :--- |
| `USERNAME_KAIH` | Required | Portal login username. |
| `PASSWORD_KAIH` | Required | Portal login password. |
| `ID_KAIH` | Optional | Student ID fallback. Automatically extracted from authenticated forms when omitted. |

## Configuration (`data_jurnal.json`)

| Key | Description |
| :--- | :--- |
| `pengaturan` | Configures `bangun_mulai`/`bangun_selesai`, `tidur_mulai`/`tidur_selesai`, `aktivitas_bangun`, and `libur_panjang_mulai`/`libur_panjang_selesai` (`YYYY-MM-DD`). |
| `ibadah.mode` | Set to `"islam"` (default) or `"non"`. When set to `"non"`, values from `ibadah.non_islam` are submitted. |
| `jurusan_aktif` | Active study preset key from `preset_materi` (`"umum"`, `"it"`, `"bisnis"`, or `"kreatif"`). |
| `hari` (item tag) | Supports `"semua"`, `"sekolah"`, `"libur"`, or specific weekday names (`"senin"` through `"minggu"`). |

## Notes

* Scheduled execution runs daily at **20:15 WIB** (`13:15 UTC`).
* A monthly keep-alive job updates `.keepalive` on the 1st of each month to prevent GitHub Actions from suspending scheduled workflows after 60 days of repository inactivity.