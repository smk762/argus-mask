# INVARIANTS.md — argus-mask

What must never happen in this repo, and the check that catches it. Each row names its check, so a failing test
names its row: fix the change, not the test. Add a row with every new check; a rule no check fully covers stays
in CLAUDE.md's "Must never happen (gaps)" until one does. `test_x::name` is `tests/test_x.py`; `must_never` is
`tests/test_must_never.py`.

| Never | Enforced by |
|---|---|
| The committed wire schema drifts from `models.py` | CI `argus-mask schema --check` (`ci.yml`; run `make schema`, commit the result) |
| The same audio, driver and seed give a different take | `test_engine::test_a_clip_gives_the_same_take_every_time`; `must_never::test_the_engine_reads_no_clock_and_no_unseeded_random` (no clock, `uuid` or unseeded RNG in `ENGINE`'s modules) |
| Mask falls back from `a2f` to `energy` | `test_push::test_a_down_driver_refuses_with_its_reason_and_never_falls_back`, `test_server::test_a2f_down_refuses_the_source_and_sends_no_energy_frames` |
| The Audio2Face server's `/health` stops being a `ServiceHealth`, or drops a field mask's driver or `a2f/check.py` reads | `test_a2f_health::test_the_body_is_a_service_health_whether_ready_or_not`, `::test_the_legacy_fields_stay_for_the_driver_and_check`, `::test_the_driver_reads_the_new_body_as_before` |
| Sound reaches a viewer before the mouth for it | `test_server::test_audio_is_held_until_the_frames_for_it_exist` |
| A viewer sends more than its status (≤ 1 KB): media, a command | `test_server::test_a_viewer_saying_anything_else_is_ignored` |
| A socket opens for another site, or a write runs for one | `must_never::test_every_socket_refuses_another_site`, `::test_every_write_refuses_another_site` (every route of both apps, so a new one is caught) |
| A page served by a host name is trusted without being listed (DNS rebinding) | `test_server::test_a_screen_served_by_name_needs_the_name_trusted` (cortex 0.6's `cross_site_refuse`; a screen at `http://morpheus:8109` needs `ARGUS_MASK_TRUSTED_HOSTS=morpheus`) |
| A live Audio2Face stream waits on its GPU lease, or takes the local host-wide lock | `test_gpu_tenant::test_a_held_lease_never_delays_the_work_and_is_released_after_it`, `::test_the_live_lease_goes_only_to_the_broker_with_no_fallback` |
| A GPU lease kind is used that `gpu-tenant.yaml` doesn't declare | `test_gpu_tenant::test_the_manifest_validates_and_agrees_with_the_leases_mask_takes` |
| A request's path reaches Blender; an asset no pack licenses is offered | `test_editor::test_an_asset_not_in_the_library_never_reaches_blender`, `::test_clothes_not_in_the_library_never_reach_blender`, `::test_the_library_offers_only_assets_with_a_stated_licence` |
| The editor replaces a face it did not make (no `preset.json` / guided `build.json`) | `test_editor::test_the_editor_never_replaces_a_face_it_did_not_make`, `::test_export_never_replaces_a_face_the_editor_did_not_make`; `test_guided_save::test_save_never_replaces_a_face_without_build_or_preset` |
| A guided face is saved without its build record (`build.json`) | `test_guided_save::test_save_writes_the_face_with_build_json`, `::test_a_guided_face_is_never_owned_without_its_build_json` |
| A guided step's refusal is bypassed: overruled, or skipped by calling a later step's route | `test_guided::test_a_step_cannot_run_on_one_that_did_not_settle`, `::test_nothing_but_an_advisory_can_be_overruled`, `::test_a_record_on_disk_that_overrules_a_refusal_is_refused`; `test_guided_save::test_save_cannot_skip_a_refused_portrait` (routes write through `put` / `overrule`, never to `results`) |
| A portrait whose record names a LoRA comes out `synthetic`; a restyle raises a portrait's kind | `test_source::test_upload_synthetic_lora_refused`, `::test_pick_synthetic_and_lora_personal`, `::test_generate_lora_refuses_synthetic`, `::test_restyle_never_raises_kind` |
| A check that could not run counts as passed | `test_guided::test_a_required_check_that_could_not_run_never_counts_as_passed`, `::test_an_optional_check_that_could_not_run_stands_as_an_advisory_never_a_pass`; `test_portrait::test_unset_curator_and_ocr_block_as_not_checked` |
| A LAM build starts on a portrait a check refused, or with a portrait other than the one its source recorded | `test_lam_build::test_a_build_never_starts_on_a_portrait_a_check_refused`, `::test_a_portrait_refused_while_the_build_waited_is_not_built`, `::test_the_portrait_is_the_one_its_source_recorded` |
| A LAM build starts with under 12 GB of host memory free, or runs on while it runs out | `test_lam_build::test_a_build_needs_twelve_gb_of_host_memory_free`, `::test_memory_is_asked_for_again_when_a_build_leaves_the_queue`, `::test_a_build_is_stopped_when_host_memory_runs_low` |
| Two LAM builds run at once; the `lam-head` lease is held while a build waits, around darkroom, or for a head that is kept | `test_lam_build::test_heads_are_built_one_at_a_time_in_the_order_asked`, `::test_the_lam_head_lease_is_held_only_while_the_pipeline_runs`; `test_source::test_source_never_imports_a_gpu_lease` (darkroom leases for itself) |
| Likeness or rest-fit scores refuse a head, or run without a settled build | `test_likeness::test_without_dinov2_identity_is_not_checked_and_the_rest_still_score`, `::test_likeness_never_starts_before_the_build`; `test_rest_fit::test_rest_never_starts_before_the_build` |
| A guided face's step runs on one that refused, failed, could not check or is stale; anything but an advisory is overruled | `test_guided::test_a_step_cannot_run_on_one_that_did_not_settle`, `::test_nothing_but_an_advisory_can_be_overruled`, `::test_a_record_on_disk_that_overrules_a_refusal_is_refused` (the record's own rules, `editor/guided.py`: a step's route writes through `put` and `overrule`, never to `results`) |
| A head under 18 or undressed is built; a full body without shoes | `test_editor::test_a_preset_under_18_is_refused`, `::test_a_preset_with_no_clothes_is_refused`, `::test_a_full_body_wears_shoes` |
| A consented face or voice is used without a record covering it now, for this use | `test_consent::test_a_consented_face_is_served_only_while_its_record_covers_it`, `::test_speak_refuses_a_revoked_voice_before_any_tts` |
| A consent record's dates are read in local time | `test_consent::test_mask_reads_today_as_cortex_does_in_utc` (mask's today is `utc_today()`) |
| A route serves a consent record (only verdicts) | `must_never::test_no_route_serves_a_consent_record` (every GET route of both apps) |
| The disclosure label is hidden by `?hud` or kiosk | `must_never::test_the_disclosure_label_never_depends_on_the_hud_or_kiosk_switches` (the page, its stylesheets and `viewer.js`: the source's shape); the label as drawn is checked only locally, a gap in CLAUDE.md |
| A revoked person's voices stay on a TTS service (deleted by the service's own id, `companion_id`) | `test_consent::test_revoking_deletes_the_voices_and_trashes_the_faces`, `::test_a_voice_the_service_renamed_is_checked_and_revoked_by_the_service_s_id` |
| A voice's clips are sent to a hosted TTS engine (argus-echo's grok, `hosted: true`) | `test_voices_page::test_a_hosted_engine_is_never_sent_the_clips_and_says_where_to_make_the_voice` |
| A face without provenance is served; `curated` is accepted; `personal` reads as cleared | `test_faces::test_a_face_without_provenance_is_refused`, `::test_a_curated_face_is_refused`, `::test_a_personal_face_needs_only_its_source_and_is_never_cleared` |
| Uncleared material in the repo, its tests or the demo | `must_never::test_every_face_the_repo_ships_is_cleared`, `test_demo::test_every_clip_in_the_spec_is_a_cleared_stock_head_on_a_built_in_scene`, `test_backgrounds::test_a_shipped_plate_holds_up_and_is_cleared` |
| Text from Broadcast or `/speak` is logged | `test_editor::test_say_speaks_through_the_tts_into_the_face`, `test_push::test_speak_says_text_through_the_configured_tts` |
| An asset pack installs from outside the catalogue, unpinned, or overwrites a file | `test_packs::test_only_a_catalogued_pinned_pack_installs`, `::test_a_download_with_the_wrong_hash_is_refused_and_the_mirror_tried`, `::test_an_installed_file_is_never_replaced` |
| A plate is kept that darkroom's sha256 doesn't match, under an unknown licence, or under a built-in scene's name | `test_backgrounds::test_a_record_that_does_not_hold_up_writes_nothing`, `::test_an_unknown_licence_is_refused_before_darkroom_is_asked`, `::test_a_plate_cannot_take_a_built_in_name` |
| A LAM archive is unpacked to disk, or past its caps | `test_splat::test_an_archive_that_breaks_a_rule_is_refused`, `::test_size_caps_hold_for_each_member_all_of_them_and_the_count` |
| A mesh's bound splats are served that don't match it (files, sha256, parts, SPZ length, triangles) | `test_bound_splats::test_splats_that_break_a_rule_refuse_the_face`, `::test_splats_ride_only_a_mesh_and_only_the_build_they_were_bound_to` |
| Demo clips made by an older engine are deployed | `test_demo::test_the_committed_clips_were_made_by_the_engine_at_head` (re-record with `demo/make_clips.py`) |
| A vendored file under `demo/vendor/dh/` is edited | `pages.yml` (`sync-shared.mjs --check`) |
| A demo or docs page runs an inline script the CSP doesn't hash | `test_demo::test_the_page_pastes_the_strip_and_allows_its_import_map_by_hash`, `::test_a_docs_page_is_csp_neutral_and_links_stay_on_site` |
| A file Blender loads by path imports the package | `must_never::test_what_blender_loads_by_path_imports_nothing_from_the_package` |
| LAM or VHAP code is copied into the repo | `must_never::test_no_file_carries_a_lam_or_vhap_licence_header`, `::test_no_lam_or_vhap_package_is_in_the_repo_or_imported_outside_the_head_builder` |
| A splat head is made outside `lam/`'s checked pipeline | CI's `lam` job (`test_lam.py`, with CPU torch): the preflight's refusals (`lam/preflight.py`: FLAME 2023 Open by sha256, our embedding), `flame_core` against a synthetic FLAME, `overrides.verify()` against stand-ins; `make_head.py` refuses at run time too |
| The image runs as root | `test_image::test_the_image_ends_on_a_non_root_user`, `::test_compose_does_not_override_the_image_user` |
