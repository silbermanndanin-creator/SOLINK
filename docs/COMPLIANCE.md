# Compliance considerations (Australia)

> **This is not legal advice, and installing StoreVision does not make a deployment lawful.** Technical controls support
> compliance but cannot establish it. Obligations depend on the state or territory, the business's size and structure,
> enterprise agreements, and how the system is actually used. Obtain advice from an Australian lawyer (workplace + privacy)
> before go-live. The summaries below were written from general knowledge; the legislation websites could not be fetched from
> the development environment, so every item marked **(verify)** must be checked against the current legislation.

## Laws most likely to apply to a NSW quick-service restaurant

| Law | Relevance | Key points (verify) |
|---|---|---|
| **Workplace Surveillance Act 2005 (NSW)** | Camera surveillance of employees at work | Written notice to employees **at least 14 days** before surveillance starts (or before a new employee starts work), stating the kind of surveillance, how it will be carried out, when it starts, whether continuous or intermittent, and whether ongoing or for a limited period; cameras (or their casings) **clearly visible**; **signs** at each workplace entrance notifying people they may be under surveillance. **No surveillance in change rooms, toilets, showers or bathing facilities.** Covert surveillance only under a magistrate's covert surveillance authority, for suspected unlawful activity. Restrictions on use and disclosure of surveillance records. |
| **Surveillance Devices Act 2007 (NSW)** | Audio and listening devices | Recording a private conversation without consent is generally an offence → StoreVision **does not record audio by default**: the relay strips audio tracks unless an administrator explicitly enables audio for a camera with a legal acknowledgement. |
| **Privacy Act 1988 (Cth) + APPs** | Personal information of customers and staff (video, POS operator IDs) | Applies to organisations with annual turnover over $3M and some smaller businesses **(verify the business's status)**. APP 1 privacy policy, APP 5 collection notices, APP 6 use/disclosure, APP 8 overseas disclosure (StoreVision is self-hosted, so footage stays in Australia unless you choose otherwise), APP 11 security and destruction when no longer needed, APP 12 access requests. The **employee records exemption** may cover some staff records held by a private employer, but not customer footage, and its scope is narrow **(verify)**. Notifiable Data Breaches scheme applies to APP entities. |
| **Privacy and Other Legislation Amendment Act 2024 (Cth)** | Reforms incl. a statutory tort for serious invasions of privacy | Introduced a cause of action for serious invasions of privacy (in effect from mid-2025) and other changes **(verify commencement and application)**. |
| **Fair Work Act 2009 (Cth)** and awards/enterprise agreements | Any disciplinary action informed by footage or exceptions | Procedural fairness before dismissal (put allegations to the employee, give an opportunity to respond, support person). StoreVision never automates outcomes and requires documented human review. |
| **PCI DSS** (card scheme rules, contractual) | Payment data from POS | Do not import full card numbers (PAN), CVV or track data. StoreVision has no PAN fields, redacts PAN-like numbers from logs, and does not need card data to work. |
| Other states | Multi-state rollouts | VIC (Surveillance Devices Act 1999 — workplace toilets/change rooms), ACT (Workplace Privacy Act 2011 — notice, consultation), others differ. Review per state before expanding. |

## How StoreVision supports these obligations

| Obligation | Product control | Status |
|---|---|---|
| Notice before surveillance | Location setting for "surveillance notice date" and a checklist (see below) | Checklist here; in-app tracking is planned (not yet built) |
| No surveillance in private areas | Camera registration asks for the area; documentation forbids private-area cameras; no covert mode exists | Process control |
| No audio by default | Audio tracks stripped before recording and viewing; enabling needs `audio_legal_acknowledgement` | Implemented + tested (`test_recording_indexed_and_audio_stripped`, `test_audio_requires_legal_acknowledgement`) |
| Purpose limitation / minimisation | Exceptions only on POS-linked events; no facial recognition, biometrics, emotion recognition or cross-camera identity tracking (will not be built) | Enforced by design |
| Access control | RBAC with location scoping; viewers can't export; MFA | Implemented + tested |
| Accountability | Append-only audit log of views, exports, reviews, rule changes | Implemented + tested |
| Retention & destruction | Configurable retention per data type (defaults: video 30 days, clips 365, raw POS 400, notifications 90, health 180); enforcement job; holds for evidence | Implemented + tested (expired recording files deleted, held ones kept) |
| Fair process | Exceptions labelled "not a finding of wrongdoing"; adverse status needs a privileged reviewer **and** written notes; no guilt or risk scores for people; flagged value is never called loss | Implemented + tested |
| Security of information | See SECURITY.md | Implemented, see known gaps |
| Disclosure to third parties (police, insurers) | Evidence packages with a stated purpose; share links that expire, are download-limited, optionally passcode-protected, and need an acknowledgement for unredacted footage; every download audited; manual redaction of bystanders | Implemented + tested. Whether a disclosure is lawful is a decision for the business (see question 6) |
| Investigations | Cases record evidence, notes, findings and who did what; a finding against a person needs `exceptions.finalize` and a written summary; the package states that exceptions are not findings | Implemented + tested. Procedural fairness (a chance to respond) is a workplace process outside the software |
| Video analytics (Phase 4) | Off by default per camera. Enabling needs `analytics.manage` and a recorded acknowledgement (name and time) of conditions: signage and notices cover analytics, no private areas, people counts only, not used to judge individual employees. Only footage recorded after the acknowledgement is analysed, on the server (no cloud). Outputs are anonymous counts, presence episodes and line crossings; no identities, no faces stored, no tracks kept after a segment (a 3-second in-memory tracker counts line crossings). After-hours snapshots have faces and heads blurred. Detections are labelled "possible" and have a review status; they are prompts, not findings. Retention: aggregates 400 days, detections and snapshots 90 days | Implemented + tested (`test_analytics.py`, `e2e/analytics.js`). Whether analytics counts need specific notice wording is question 7 |
| Face blurring for disclosure | Optional automatic face blurring in redacted copies uses a face *detector* (YuNet) only: it finds face boxes to obscure and computes no embeddings or identity. It can miss faces (small, turned, occluded), so the dialog and manifest say to check the result before sharing | Implemented + tested (`test_redaction_blurs_faces_automatically`) |
| Access / correction requests (APP 12/13) | Search by date/register; export of a person's records is manual for now | Partial |

## Go-live checklist (per location)

- [ ] Legal advice obtained on surveillance notice, privacy policy and employee consultation
- [ ] Written surveillance notice issued to every employee ≥ 14 days before activation; acknowledgement kept
- [ ] New starters receive the notice before starting work
- [ ] Visible signage at every entrance (customers and staff)
- [ ] Every camera is visible; none covers toilets, change rooms, showers or rest/break areas where privacy is expected
- [ ] Audio disabled on cameras and NVR
- [ ] If video analytics is enabled on a camera: notices and signage mention automated counting; the camera does not cover private or break areas; managers know counts are estimates and are not used to assess individual staff
- [ ] Privacy policy and collection notice updated to cover CCTV + POS analytics, purposes, retention, access requests
- [ ] Workplace policy states how exceptions are reviewed and that no action is taken without investigation and a chance to respond
- [ ] Retention periods agreed and configured; legal-hold process defined
- [ ] Roles assigned on least privilege; MFA on owner/LP accounts; leavers removed
- [ ] Only operator IDs (not names) imported from POS where possible
- [ ] Data breach response plan (NDB scheme) documented
- [ ] Union/employee consultation obligations under the applicable award/agreement checked

## Unresolved questions for legal review

1. Is the business an APP entity (turnover, related bodies, other triggers)?
2. Exactly which staff data falls within the employee records exemption, and does it cover footage linked to POS operator IDs?
3. Required content and timing of the Workplace Surveillance Act notice for a 7-day, multi-shift workforce with casual staff.
4. Whether exception reviews and their notes are "surveillance records" with additional use/disclosure limits.
5. Retention periods appropriate for footage used in a workplace investigation or police referral.
6. Requirements before sharing footage with police or insurers, and how to document it.
7. Whether customer-facing signage and the workplace surveillance notice must mention POS linkage or automated video analytics (people counting, after-hours detection).
8. Whether anonymous people counts and line crossings are personal information in this setting (they are derived from footage of identifiable people, even though no identity is kept).
