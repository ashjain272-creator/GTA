# Decision Log (ADR format)

Append-only. A decision is superseded by a later ADR, never edited in place
beyond status changes. Revisiting requires new evidence or a changed condition.

Role tags: [ARCH] systems architect, [MEDIA] media engineer, [SEC] security,
[RIGHTS] business/rights analyst, [QA], [WRITER].

---

## ADR-0001 Repository root is the project root  [ARCH]
- **Date:** 2026-11-21 · **Status:** Accepted
- **Question:** Spec 2.4 shows the layout under a `clipops/` directory. The
  operator's Git repository (`GTA`) is empty. Nest the layout or use the repo root?
- **Options:** (a) `GTA/clipops/...`; (b) layout at repo root, Python package
  named `clipops` under `src/clipops/`.
- **Choice:** (b). The repo is the project; nesting adds a path segment to every
  command and CI step with no separation benefit.
- **Consequences:** Paths in docs are repo-relative (`docs/`, `src/clipops/`).
  Recorded as amendment AM-01.
- **Revisit if:** the repo comes to hold more than one project.

## ADR-0002 Development host is not the production host  [ARCH]
- **Date:** 2026-11-21 · **Status:** Accepted
- **Context:** This session runs in an ephemeral cloud container (4 vCPU Xeon,
  15.7 GiB RAM, no GPU, no working hardware encoder; see HARDWARE_REPORT.md,
  role `cloud-dev-container`). No operator computer is attached (checked:
  zero shared folders available).
- **Choice:** Treat the container as a dev/CI host only. Every hardware-dependent
  decision in spec 5.6 (#4, #5, #7, #9, #12 and concurrency) is **deferred**
  until `scripts/inspect_hardware.py --role operator-machine` output exists.
  Hardware-independent work proceeds.
- **Consequences:** Gate G0 cannot be fully passed (hardware report must
  describe the real machine). Blocker B-01. Code must be portable
  (Linux/macOS/Windows) because the operator's OS is unknown.
- **Revisit if:** operator states the container itself is the intended
  production host (it is ephemeral and has no GPU, so this is not recommended).

## ADR-0003 Phase 0 language and test stack  [ARCH]
- **Date:** 2026-11-21 · **Status:** Accepted (provisional; full decision 5.6 #1 in Phase 1)
- **Choice:** Python ≥3.11 core package, pytest, PyYAML, jsonschema. Scripts
  that must run before installation (hardware inspection, credential presence)
  are standard-library only.
- **Evidence:** The media/ML ecosystem the spec names (faster-whisper,
  PySceneDetect, OpenCV, pyannote) is Python-first [ASSUMPTION A-008 until
  Phase 1 comparison]. Container has Python 3.13, pytest 9.1, ffmpeg 6.1.1 [MEASURED].
- **Revisit if:** Phase 1 comparison (5.6 #1) finds a stage needing another
  runtime (e.g. Node for motion graphics).

## ADR-0004 No stubbed CLI commands  [QA]
- **Date:** 2026-11-21 · **Status:** Accepted
- **Choice:** The CLI registers only implemented commands. Appendix A.6 commands
  appear as each stage lands with tests. Spec 2.7 forbids placeholders that look
  like finished features.

## ADR-0005 Default publishing autonomy L0 until approvals exist  [RIGHTS]
- **Date:** 2026-11-21 · **Status:** Accepted
- **Context:** No platform credentials are present (config/credentials_presence.json).
  TikTok forces private visibility for unaudited clients; YouTube documentation
  is inconsistent on the private-only restriction (EVIDENCE E-001..E-004).
- **Choice:** All platforms start at L0 (prepare-only bundles). L1 is enabled per
  platform once an approved integration and operator consent exist. Spec 11.6
  says default L1/L2. L0 is stricter, so it does not weaken a requirement.

## ADR-0006 Walking-skeleton ASR engine: faster-whisper (provisional)  [ML]
- **Date:** 2026-11-21 · **Status:** Accepted for the skeleton only. Decision 5.6 #4 stays open.
- **Options tried:** pocketsphinx 5.1.1 (bundled en-us model, offline):
  transcript was unrelated to the speech on a clean 11.6 s TTS clip (E-018).
  faster-whisper 1.2.1 (CTranslate2 int8, CPU): tiny.en, base.en and small.en
  got every word right on the same clip (E-013).
- **Choice:** faster-whisper `base.en` int8 as the default in
  `config/settings.example.yaml`. Audio is decoded by FFmpeg into float32 and
  passed as an array, which avoids a PyAV API incompatibility (E-019).
- **Revisit:** Phase 1 benchmark on the operator machine with real gaming audio
  (B-01, B-02). No accuracy claim is made from synthetic speech.

## ADR-0007 Skeleton artefact store: per-source JSON files  [ARCH]
- **Date:** 2026-11-21 · **Status:** Accepted for Phases 0-1. Decision 5.6 #3 (SQLite vs PostgreSQL) stays open.
- **Choice:** each stage writes one JSON artefact under `data/work/<source_id>/`.
  Writes are atomic (temp file + fsync + rename). Each artefact embeds its
  input key = hash(code version, stage version, upstream keys, relevant config).
  A matching key means the stage is skipped on rerun.
- **Why:** this is the smallest thing that gives resumability (P9) and
  inspectable state, and it defers the DB choice until query needs are known.
- **Known limits:** no cross-source queries, no locking for parallel workers.
  Both are needed by Phase 4 (library ranking) and will drive the DB decision.

## ADR-0008 Cloud environment for this repository  [SEC]
- **Date:** 2026-11-21 · **Status:** Accepted (operator approved in the session)
- **Context:** the default cloud environment blocked huggingface.co, so no ASR
  model weights could be downloaded (E-012).
- **Choice:** a personal environment "GTA", scoped to this repository, that adds
  Hugging Face hosts only (huggingface.co, its LFS/Xet CDN hosts and
  us.aws.cdn.hf.co). Package registries were already allowed.
- **Consequence:** CI and the operator machine download models from the same hosts.

## ADR-0009 Publishing route per platform  [GROWTH, RIGHTS]
- **Date:** 2026-11-22 · **Status:** Accepted. Supersedes the platform assumptions in ADR-0005's context (L0 default unchanged).
- **Evidence:** E-020-E-028 (VERIFIED, PLATFORM_LIMITS.md).
- **YouTube (first integration target):** `videos.insert` with OAuth. No audit
  needed at our volume (100 uploads/day default). The unverified-project
  private restriction is gone, so **the adapter must always send
  `privacyStatus` explicitly** (`private` at L1) and must set
  `hasPaidProductPlacement`, `selfDeclaredMadeForKids` and
  `containsSyntheticMedia`. Never rely on defaults.
- **TikTok:** Direct Post's intended-use rules exclude tools for one's own
  accounts (E-024), so no Direct Post audit application is planned. The target
  is the **inbox/draft upload** (`video.upload`): the operator finishes each
  post in the TikTok app, which also satisfies L1/L2 human release. If scope
  approval is refused, TikTok stays at L0 (ready-to-post bundle).
- **Instagram:** Facebook Login for Business variant, so that resumable upload
  of local files avoids public hosting (E-027). This requires a Business or
  Creator account linked to a Page.
- **Twitch:** source only. Clip files only for the operator's own channel or
  channels where the operator is an editor with written creator permission
  (classes A/B).
- **Packaging consequence:** no channel watermark or logo burned into videos
  destined for TikTok (E-025). The render needs per-platform overlays.
- **Revisit if:** TikTok publishes a personal-creator route or app review rejects `video.upload`.

## ADR-0010 Audio-event model for the music screen: YAMNet via LiteRT  [ML, RIGHTS]
- **Date:** 2026-11-22 · **Status:** Accepted (provisional, pending calibration on real footage)
- **Need:** R26 (licensed music in GTA radio) is a top-five risk, and YouTube
  blocks Shorts over 1 min that have any claim (E-031).
- **Options:** AST (BSD-3; ONNX available, but needs Kaldi fbank features
  reimplemented and is about 350 MB); PANNs (Apache-2.0; Zenodo weights not
  reachable); YAMNet TFLite (Apache-2.0, about 4 MB, takes raw 16 kHz audio
  directly, no feature code).
- **Choice:** YAMNet through `ai-edge-litert` (Apache-2.0), part of the `asr`
  extra. Weights are fetched from a pinned URL and verified by sha256 (E-036).
- **Gates:** a candidate is rejected if more than 10 % of its windows score
  Music ≥ 0.30. QA rejects a render with detected music. If the model or
  runtime is missing, everything **fails closed**. Thresholds are hypotheses
  (E-037).
- **Known limits:** a classifier cannot tell licensed music from
  royalty-free music, and quiet music under engine noise may be missed. Mute or
  replace is not implemented, so music means rejection for now.
- **Bonus signal:** explosion/gunshot/laughter/scream/crash scores are stored
  per window for the Phase 4 ranker.

## ADR-0011 L0 bundles and an offline publish gate  [GROWTH, QA]
- **Date:** 2026-11-22 · **Status:** Accepted
- **Choice:** `clipops package make <short> --platform X` writes a folder with
  a platform-specific export (per `config/platforms/*.yaml`), a cover frame,
  **draft** text derived from the transcript, required flags and manual
  posting steps. It also evaluates the spec 11.7 gate offline: rights scope,
  QA pass, render hash unchanged since QA, open review flags, creative review,
  contribution test (≥2), duration and autonomy level. A bundle that is not
  ready says "NOT READY: do not post" on its first line.
- **Why:** L0 is useful before any platform approval. A gate that blocks
  skeleton output proves the gate works.
- **Not done:** no titles optimised for performance (no evidence; S2), no
  posting, no duplicate check against publication history (no history yet).

## ADR-0012 Hardware-dependent choices for the operator's Mac mini (M4, 16 GB)  [MEDIA, ML, ARCH]
- **Date:** 2026-11-24 · **Status:** Provisional. Partially supersedes the
  deferral in ADR-0002. Encoder results and benchmarks are still pending.
- **Evidence:** E-040, E-041, docs/HARDWARE_OPERATOR.md.
- **Choices:**
  1. ASR candidates to benchmark on the Mac: faster-whisper int8 CPU (current
     default), whisper.cpp + Metal, MLX Whisper; sizes up to medium.
  2. Drafts may use h264_videotoolbox once its encode test passes. Finals stay
     libx264 pending a quality comparison.
  3. `resources.max_heavy_jobs: 2` unchanged (16 GB shared by ASR and render).
  4. Real-footage runs stay blocked by disk space (B-08).
- **Revisit when:** the operator-machine hardware.json and benchmark results exist.

## ADR-0013 URL acquisition with yt-dlp for rights-recorded YouTube videos  [ARCH, RIGHTS]
- **Date:** 2026-11-25 · **Status:** Accepted on operator instruction (AM-29)
- **Choice:** `clipops source add <youtube-url> --declare-rights A|B [--grant f.json]`
  downloads the single item (≤1080p, merged to MP4, rate-limited) with yt-dlp
  (Unlicense, optional extra `acquire`), then registers it like a file, with
  `platform: youtube` and `origin_url`. Provenance goes in the rights record.
- **Not verified end to end:** YouTube is unreachable from the cloud
  environment (exact-host allowlists cannot cover YouTube's dynamic media
  hosts), so only a mock-downloader test exercises the flow (B-09).

## ADR-0014 Acquisition scope after AM-30  [RIGHTS, SEC]
- **Date:** 2026-11-25 · **Status:** Accepted
- **Choice:** `source add <url> --declare-rights E --attest "<basis>"` is
  accepted. Optional cookies come from an env-var path. `@channel` and
  playlist URLs are accepted for class A/B with coverage, up to `max_items` per
  run. `FORBIDDEN_KEYS` (proxy, source_address, impersonate, geo_bypass*,
  cookiesfrombrowser, username, password) is asserted before every download.
  Bot checks and DRM end the run with a policy error.
- **Security note:** a cookie file is a live login credential. It must stay
  outside the repo, and in cloud sessions it should come from a spare
  account (R37).

## ADR-0015 Editing engine: styles, timeline, effects, hooks  [EDIT, MEDIA]
- **Date:** 2026-11-25 · **Status:** Accepted (parameters are hypotheses until reviewer and operator data exist)
- **Styles:** `config/styles.yaml` holds the 5 Appendix B styles plus the 4
  B.7 styles. meme_reaction, commentary_overlay, tutorial_tip and
  compilation_countdown are marked unavailable with reasons (missing operator
  reactions or commentary, no mechanic detection, single moment).
- **Selection:** `editing/styles.py` fits style ranges to a moment profile
  (energy, humour, dialogue, impact, calm) with a recency penalty above 40 %
  share. Reasons, runner-up, all scores and exclusions are recorded in the plan.
- **Plan:** cold-open teaser when the payoff sits after 40 % of the clip
  (cut points never inside words; the reaction sentence is completed). Speed
  ramp only where no speech overlaps. Punch-ins anchored on the payoff and on
  stressed lines, capped per 10 s with minimum spacing. Effects come from the
  registered, project-synthesised SFX only: no stacking within 0.35 s, never
  over speech, at most twice each.
- **Render:** sendcmd-driven crop, per-segment trim/speed with fps
  duplication, concat, zoompan, eq grade, libass captions (pop_word, karaoke,
  fade, none) plus a hook banner, end freeze, timestamp regularisation. Audio:
  stem, then SFX mixed relative to the stem peak, then two-pass loudnorm with a
  measured true-peak retry loop.
- **Integrity:** hook text is verbatim transcript or factual labels only.
  Contributions are labelled "automated", and the publish gate still requires
  human and creative review.

## ADR-0016 Smart framing  [MEDIA]
- **Date:** 2026-11-25 · **Status:** Accepted (provisional)
- **Method:** motion-energy window search at 192×108 and 10 fps; contrast
  saliency when the subject is still; instant reframe at scene cuts (from scene
  detection); dead zone, smoothing and a speed limit. For third-person games
  (`camera: third_person` in the game registry, set for Rockstar titles) the
  crop is centre-weighted and follows motion only partly. Otherwise blur_fill
  when no subject is trackable.
- **Captions:** moved to an upper band when the tracked subject sits in the
  default caption band.
- **Not implemented:** facecam detection or layouts, learned subject detection.

## ADR-0017 Ranker v1 with audio events  [ML]
- **Date:** 2026-11-25 · **Status:** Accepted (unvalidated on real footage)
- **Signals:** impact (explosion, gunshot, crash), laughter, scream, the
  reaction pattern (an exclamation or laugh within 3 s after the payoff), a
  setup line ("watch", "going to") before it, plus loudness, density and cuts.
  Viability weights payoff 0.28, hook 0.18, story arc 0.18, intensity 0.14,
  laugh/scream 0.10, density 0.07, visual 0.05. The payoff time is stored for
  the planner. Model version `heuristic-v1-events`.

## ADR-0018 Real-footage hardening (night run 2026-11-25)  [EDIT, MEDIA, QA]
- **Context:** the operator asked for autonomous testing on a YouTube GTA VI
  link. YouTube blocked the download (E-045), so testing used the openly
  licensed real corpus (E-048).
- **Changes adopted:** direct-file acquisition with licence grants;
  licence-aware music gate (`grant.covers_audio`); event-seeded action
  candidates; cut-aware and sentence-aligned boundaries; per-window flash
  mitigation plus a QA repair loop; black-edge trimming; caption minimum
  duration, merging, rebalancing and phrase-aware chunking; profanity masking
  with a brand-safety flag; hooks from scored phrases for unpunctuated
  speech; first-person crosshair lock; deterministic loudness loop (E-046);
  stage cache keys include a source-code hash.

## ADR-0019 Two-pass captions  [ML]
- **Date:** 2026-11-25 · **Status:** Accepted
- **Choice:** base.en for the whole source (fast scan), then small.en
  re-transcribes each chosen clip window (±1 s). Words that both models
  produce are marked verified, with confidence floored at 0.9. Disagreements
  keep their own confidence and still raise the human-review flag when low.
- **Cost:** about 6 s per 20 s clip on 4 vCPU (E-049).

## ADR-0020 Post text: grounded, capped, and learned from real results  [GROWTH]
- **Date:** 2026-11-29 · **Status:** Accepted
- **Context:** the operator wants captions, words and hashtags that get the most views.
  No source measures that for this channel; platform pages give only limits (E-056).
- **Choice:** `packaging/metadata.py` writes titles, captions and hashtags from the clip
  itself: the speaker's line, the game name, measured moment signals, and the licence
  credit. Hashtag caps per platform (YouTube 3 shown + never near 60, Instagram 5,
  TikTok 5). Unrelated trending tags and claims the clip cannot prove are never used.
  Every short gets one of two title variants (quote-led or context-led), assigned 50/50
  by short id and logged in `data/metadata_log.jsonl`.
- **Learning:** once posts exist (L1+), analytics per variant decide which wording to keep,
  with a minimum sample before any conclusion. Until then the effect on views is
  unmeasured and stated as such (spec 18.2 S2, principle 8).
- **Rejected:** copying "viral hashtag" lists (misleading metadata; YouTube spam policy),
  clickbait phrasing (integrity; also removed by banned_phrases).

## ADR-0021 Beat-synced montage edits (sports, skills, highlight edits)  [EDIT, MEDIA]
- **Date:** 2026-11-29 · **Status:** Accepted (v1)
- **Context:** the operator wants edits beyond captioned clips: e.g. a football player edit cut to music.
- **Choice:** `src/clipops/montage/`: numpy beat tracking (spectral-flux onsets, autocorrelation tempo,
  DP beat tracker, downbeat phase, drop detection); shot scoring by motion energy and action peak,
  with optional tags (hero, finale, teaser, calm); an edit grammar: cold-open slow-motion teaser under
  the title, build (a cut per bar), drop (cuts on 2/1-beat pattern, zoom punch on each cut, velocity
  ramps real-time into the action then 0.4x), slow-motion finale and fade on the last downbeat.
  Picture length comes from absolute beat times (no drift). Loudness loop to -14 LUFS, <= -1.5 dBTP.
  `scripts/make_montage.py` runs it on any folder of clips plus a track.
- **Limits (stated):** hero-shot quality needs tags or better action detection (ball/player detection
  is not implemented); no white flashes (photosensitivity); music and footage must be licensed for
  the intended use; commercial match footage and label music are not available to this system.
