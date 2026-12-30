######################################################################################################################################################
# ファイル   : confirmation_scenarios.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""項目に対応した既存の隔離検査を実行し、実機の結果と区別する。"""
import contextlib
import io
from pathlib import Path
import sys
import unittest




HERE = Path(__file__).resolve().parents[2]

# ここで指定する検査は、合成データと模擬接続だけを使う。
RECOVERY = {
    'H07-02': (
        'validate.security.test_controller_recovery.RecoveryTests.test_retry',
        'validate.security.test_controller_recovery.RecoveryTests.test_started',
        'validate.security.test_controller_recovery.RecoveryTests.test_start',
        'validate.security.test_controller_recovery.RecoveryTests.test_two_hosts',
        'validate.security.test_controller_recovery.RecoveryTests.test_start_resume',
        'validate.security.test_controller_recovery.RecoveryTests.test_normal_boot',
    ),
    'H08-02': (
        'validate.security.test_controller_recovery.RecoveryTests.test_away_restart',
        'validate.security.test_controller_recovery.RecoveryTests.test_clear_block',
        'validate.security.test_controller_recovery.RecoveryTests.test_move',
        'validate.security.test_controller_recovery.RecoveryTests.test_moved_boot',
        'validate.security.test_controller_recovery.RecoveryTests.test_watchers',
        'validate.security.test_controller_recovery.RecoveryTests.test_allocation',
        'validate.security.test_controller_recovery.RecoveryTests.test_transfer_resume',
        'validate.security.test_controller_recovery.RecoveryTests.test_ceph_warnings',
        'validate.security.test_controller_recovery.RecoveryTests.test_delivery',
        'validate.security.test_controller_recovery.RecoveryTests.test_quorum',
        'validate.security.test_controller_recovery.RecoveryTests.test_before_guests',
    ),
    'B09-03': (
        'validate.security.test_controller_recovery.RecoveryTests.test_away_return',
        'validate.backup.test_degraded.DegradedTests.test_location',
        'validate.backup.test_degraded.DegradedTests.test_timers',
        'validate.backup.test_degraded.DegradedTests.test_retry',
        'validate.backup.test_recovery_control.RecoveryTests.test_retention',
        'validate.security.test_controller_recovery.RecoveryTests.test_return',
        'validate.security.test_controller_recovery.RecoveryTests.test_return_resume',
        'validate.security.test_controller_recovery.RecoveryTests.test_gate',
    ),
    'R08-02': (
        'validate.backup.test_recovery_control.RecoveryTests.test_force',
        'validate.backup.test_recovery_control.RecoveryTests.test_save',
        'validate.backup.test_recovery_control.RecoveryTests.test_settings',
        'validate.backup.test_recovery_control.RecoveryTests.test_extras',
        'validate.backup.test_recovery_control.RecoveryTests.test_ceph',
        'validate.backup.test_recovery_control.RecoveryTests.test_boot',
        'validate.backup.test_degraded.DegradedTests.test_reader_health',
        'validate.backup.test_degraded.DegradedTests.test_reader_install',
        'validate.backup.test_degraded.DegradedTests.test_readonly',
        'validate.backup.test_degraded.DegradedTests.test_stream',
        'validate.backup.test_degraded.DegradedTests.test_offline',
        'validate.backup.test_recovery_control.RecoveryTests.test_smb',
        'validate.backup.test_recovery_control.RecoveryTests.test_preserve',
        'validate.backup.test_recovery_control.RecoveryTests.test_guest',
        'validate.backup.test_recovery_control.RecoveryTests.test_relation',
        'validate.backup.test_recovery_control.RecoveryTests.test_flow',
        'validate.backup.test_recovery_control.RecoveryTests.test_rollback',
        'validate.backup.test_recovery_control.RecoveryTests.test_cleanup',
        'validate.backup.test_degraded.DegradedTests.test_manifest',
        'validate.backup.test_degraded.DegradedTests.test_isolated_import',
        'validate.backup.test_degraded.DegradedTests.test_rebuild',
    ),
    'H05-04': (
        'validate.confirmation.run.test_confirmation_records.EvidenceTests.test_publication',
        'validate.security.test_controller_recovery.RecoveryTests.test_reconnect',
        'validate.security.test_controller_recovery.RecoveryTests.test_release_once',
        'validate.security.test_security_operations.SecurityOperationTests.test_incident_partial_failure_stays_isolated_and_can_retry',
    ),
}
POOL_TEST = 'validate.network.test_calico_pools.PoolTests.test_'
ENDPOINT_TEST = 'validate.crosscutting.test_rollout.RolloutTests.test_'
INTEGRATION = {
    'K06-02': tuple(POOL_TEST + name for name in ('create', 'snapshot_without_pool', 'retry', 'cluster')),
    'S08-03': tuple(POOL_TEST + name for name in ('identity', 'admission', 'remove_workers', 'routes'))
}
SUPPLEMENTS = {'K07-01': ENDPOINT_TEST + 'endpoint_hosts', 'K07-02': ENDPOINT_TEST + 'api_clients'}
WINDOWS = frozenset(('O11-09', 'S04-01', 'S07-04', 'S07-05', 'S07-06', 'S07-07', 'S07-08', 'S07-10'))
EXERCISES = {}
SCENARIOS = {
    'M11-04': (
        'validate.confirmation.game.test_trial_vm.TrialTests.test_moved_and_leftover',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_replaced',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_retry',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_boot',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_residue',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_shortage',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_operation_gate',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_defer_and_configuration',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_expire',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_timer_cleanup',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_streaks',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_immediate_stop',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_sample',
        'validate.confirmation.game.test_trial_vm.TrialTests.test_maxima',
    ),
    'B06-04': (
        'validate.backup.test_restore_security.SecurityTests.test_fixed',
        'validate.backup.test_restore_lifecycle.RetiredBackupTests.test_daily_rehearsal',
        'validate.backup.test_restore_lifecycle.RetiredBackupTests.test_game_switch',
        'validate.backup.test_restore_security.SecurityTests.test_db',
        'validate.backup.test_operation_recovery.RestoreTests.test_recover_work_pod'
    ),
    'B07-06': (
        'validate.backup.test_restore_security.SecurityTests.test_manifest',
        'validate.backup.test_degraded.DegradedTests.test_manifest',
        'validate.backup.test_restore_lifecycle.RetiredBackupTests.test_game_switch'
    ),
    'B08-04': (
        'validate.backup.test_backup_recovery_boundaries.RestoreAndResourceTests.test_auto_prune_preserves_verified_pending_foreign_and_incomplete',
        'validate.backup.test_recovery_control.RecoveryTests.test_retention',
        'validate.backup.test_backup_recovery_boundaries.StoreTests.test_prune_residue',
        'validate.backup.test_backup_recovery_boundaries.StoreTests.test_prune_full_under_limit'
    ),
    'C01-03': (
        'validate.confirmation.run.test_confirmation_results_lifecycle.LifecycleTests.test_none_is_not_a_new_pass_or_date',
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_verified_snapshot',
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_live_expiration',
        'validate.maintenance.test_recovery_triggers.TriggerTests.test_retry_publication',
        'validate.security.test_continuous_review.ContinuousTests.test_csv_git_and_badge'
    ),
    'C01-04': (
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_interrupt',
        'validate.maintenance.test_recovery_triggers.TriggerTests.test_only_repeatable',
        'validate.maintenance.test_recovery_triggers.TriggerTests.test_operation_anchors',
        'validate.confirmation.run.test_confirmation_results_lifecycle.LifecycleTests.test_screen_cli',
        'validate.confirmation.run.test_confirmation_results_lifecycle.LifecycleTests.test_screen_records'
    ),
    'M01-04': (
        'validate.bootstrap.test_apps.MinecraftTests.test_complete_initialization_rerun_backs_up_and_reapplies_settings',
        'validate.backup.test_backup_recovery_boundaries.RestoreAndResourceTests.test_initialization_waits_for_all_six_bluemap_configs',
    ),
    'N04-06': (
        'validate.security.test_recovery_integration.IntegrationTests.test_priority',
        'validate.security.test_recovery_integration.IntegrationTests.test_limit',
        'validate.security.test_recovery_integration.IntegrationTests.test_claimed_resume',
        'validate.security.test_recovery_integration.IntegrationTests.test_resume_before_health',
    ),
    'N04-07': (
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_contention',
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_weekly',
        'validate.maintenance.test_recovery_triggers.TriggerTests.test_guard',
    ),
    'N04-08': (
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_heartbeat',
        'validate.maintenance.test_recovery_triggers.TriggerTests.test_badge_notice',
        'validate.maintenance.test_recovery_triggers.TriggerTests.test_web_notice',
    ),
    'N04-09': (
        'validate.security.test_security_operations.SecurityOperationTests.test_ssh_counts_new_logins_except_exact_automation_key',
        'validate.security.test_security_operations.SecurityOperationTests.test_failed_login_notification_keeps_cursor',
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_delivery',
        'validate.security.test_security_operations.SecurityOperationTests.test_login_continues',
        'validate.security.test_security_operations.SecurityOperationTests.test_login_summary',
        'validate.security.test_security_health.SecurityHealthTests.test_admin_expiry'
    ),
    'O14-02': (
        'validate.security.test_github_rules.GithubRulesTests.test_create_repair_and_retry',
        'validate.security.test_github_rules.GithubRulesTests.test_other_writing_keys_and_api_failure_stop',
        'validate.maintenance.test_automatic_operations.AutomaticTests.test_keys',
        'validate.maintenance.test_recovery_triggers.RegistrationTests.test_foreign',
    ),
    'R07-02': (
        'validate.security.test_node_guard.NodeGuardTests.test_rules',
        'validate.security.test_node_guard.NodeGuardTests.test_active_gate',
        'validate.backup.test_restore_security.SecurityTests.test_race',
        'validate.backup.test_restore_security.SecurityTests.test_final_cut',
        'validate.backup.test_restore_security.SecurityTests.test_unconfirmed',
        'validate.backup.test_restore_security.SecurityTests.test_barrier',
        'validate.backup.test_restore_security.SecurityTests.test_disconnect',
        'validate.security.test_node_guard.NodeGuardTests.test_emergency_revocation',
    ),
    'R08-05': (
        'validate.backup.test_recovery_control.RecoveryTests.test_force',
        'validate.backup.test_recovery_control.RecoveryTests.test_shutdown',
        'validate.backup.test_recovery_control.RecoveryTests.test_stop_reason',
    ),
    'S06-08': (
        'validate.security.test_ssh_keys.SshKeyTests.test_new_keys_replace_everything_old',
        'validate.security.test_ssh_keys.SshKeyTests.test_second_run_keeps_the_new_keys',
        'validate.security.test_ssh_keys.SshKeyTests.test_interrupted_hand_over_can_be_run_again',
        'validate.security.test_ssh_keys.SshKeyTests.test_protected_and_unfilled_hosts_are_refused',
    ),
    'S07-06': (
        'validate.security.test_continuous_review.MergeReview.test_combined_limits',
        'validate.security.test_continuous_review.MergeReview.test_hourly',
        'validate.security.test_continuous_review.MergeReview.test_alert',
    ),
    'S07-07': (
        'validate.security.test_continuous_review.MergeReview.test_direct',
        'validate.security.test_continuous_review.MergeReview.test_generated_history',
        'validate.security.test_continuous_review.MergeReview.test_push_environment',
    ),
    'S07-08': (
        'validate.security.test_continuous_review.MergeReview.test_gate',
        'validate.security.test_continuous_review.ContinuousTests.test_switch',
        'validate.security.test_continuous_review.MergeReview.test_generation_input',
    ),
    'S07-10': (
        'validate.security.test_component_audit.ComponentTests.test_reviews',
        'validate.security.test_component_audit.ComponentTests.test_review_status',
        'validate.security.test_component_audit.ComponentTests.test_inputs',
    ),
    'S08-07': (
        'validate.network.test_public_security.PublicSecurityTests.test_web_config_matches_source_and_has_no_header_bypass',
        'validate.network.test_public_security.PublicSecurityTests.test_bluemap_does_not_emit_player_information',
        'validate.network.test_public_security.PublicSecurityTests.test_navidrome_auth_limits_and_registration',
    ),
    'S08-08': (
        'validate.security.test_node_guard.NodeGuardTests.test_reapply_gateway',
        'validate.security.test_node_guard.NodeGuardTests.test_wait_and_notice',
        'validate.security.test_node_guard.NodeGuardTests.test_retry_and_timed_exclusion',
    ),
    **INTEGRATION,
    **RECOVERY,
    'M11-03': ('validate.confirmation.game.test_trial_vm.TrialTests.test_channel', 'validate.confirmation.game.test_trial_vm.TrialTests.test_false_success', 'validate.confirmation.game.test_trial_vm.TrialTests.test_proxy_allowlist', 'validate.confirmation.game.test_trial_vm.TrialTests.test_digest', 'validate.confirmation.game.test_trial_vm.TrialTests.test_guard', 'validate.confirmation.game.test_trial_vm.TrialTests.test_oci'),
    'S07-04': 'validate.security.test_continuous_review.ContinuousTests.test_ai',
    'S07-05': 'validate.security.test_continuous_review.ContinuousTests.test_review',
    'W01-04': ('validate.maintenance.test_homepage_configuration.HomepageConfigurationTests.test_both_backgrounds', 'validate.maintenance.test_homepage_configuration.HomepageConfigurationTests.test_unknown_and_corrupt_background'),
    'W01-06': 'validate.maintenance.test_homepage_runtime.HomepageRuntimeTests.test_node_runtime',
    'W01-07': (
        'validate.network.test_homepage_access.HomepageAccessTests.test_create_and_idempotent_rerun',
        'validate.network.test_homepage_access.HomepageAccessTests.test_lost_write_response_resumes_owned_resources',
        'validate.network.test_homepage_access.HomepageAccessTests.test_foreign_overlap_is_never_modified',
        'validate.network.test_homepage_access.HomepageAccessTests.test_bypass_and_removed_verification_are_detected',
        'validate.network.test_homepage_access.HomepageAccessTests.test_removed_stop_check_is_detected',
        'validate.network.test_homepage_access.HomepageAccessTests.test_full_fourteen_routes_failure_retry_and_rename',
        'validate.network.test_homepage_access.HomepageAccessTests.test_finish_keeps_old_protection_until_route_readback',
        'validate.network.test_homepage_access.HomepageAccessTests.test_metadata_failure_never_marks_initial_setup_complete',
        'validate.network.test_homepage_access.HomepageAccessTests.test_open_record_and_all_anonymous_paths',
        'validate.network.test_homepage_access.HomepageAccessTests.test_normal_and_timed_open_never_scale_before_access',
        'validate.network.test_homepage_access.HomepageAccessTests.test_restore_and_backup_never_resume_unprotected_connector',
        'validate.network.test_homepage_access.HomepageAccessTests.test_daily_failure_closes_even_if_notification_fails',
        'validate.network.test_homepage_access.HomepageAccessTests.test_health_emergency'
    ),
    'W01-08': 'validate.maintenance.test_homepage_configuration.HomepageConfigurationTests.test_generated_files_and_argo_restart_match_source',
    'W01-05': (
        'validate.security.test_homepage_security.HomepageSecurityTests.test_display_has_only_selected_values',
        'validate.security.test_homepage_security.HomepageSecurityTests.test_entry_restricts_routes_hosts_and_headers',
        'validate.security.test_homepage_security.HomepageSecurityTests.test_changed_runtime_configuration_is_rejected',
        'validate.security.test_homepage_security.HomepageSecurityTests.test_music_disabled_card',
        'validate.security.test_homepage_security.HomepageSecurityTests.test_browser_worker_uses_component_id',
        'validate.confirmation.configuration.test_confirmation_boundaries.BoundaryTests.test_screen_data'
    ),
    'C01-01': 'validate.confirmation.run.test_confirmation_production.ProductionTests.test_workflow_contract',
    'C01-02': (
        'validate.confirmation.run.test_confirmation_production.ProductionTests.test_output_and_rejection',
        'validate.confirmation.run.test_confirmation_repository.RepositoryTests.test_existing_pair',
        'validate.confirmation.run.test_confirmation_suite.SuiteTests.test_receipt_pair',
        'validate.confirmation.configuration.test_confirmation_boundaries.BoundaryTests.test_cli'
    ),
    'O05-01': ('validate.confirmation.configuration.test_confirmation_versions.VersionObservationTests.test_catalog_sync_changes_all_copies_in_isolation', 'validate.versions.test_version_upgrade.VersionUpgradeTests.test_real_catalog_and_minecraft_guards', 'validate.versions.test_version_upgrade.VersionUpgradeTests.test_catalog_detects_one_old_copy_and_unowned_version'),
    'O02-22': ('validate.security.test_credentials.CredentialTests.test_backup_password_reconnect_and_failure_restore', 'validate.security.test_credentials.CredentialTests.test_backup_password_uses_current_os_authentication', 'validate.security.test_credentials.CredentialTests.test_later_failure_restores_old_smb_authentication'),
    'R01-02': 'validate.confirmation.configuration.test_confirmation_versions.VersionObservationTests.test_portable_ssh_selection_and_permissions',
    'O08-01': (
        'validate.versions.test_version_upgrade.VersionUpgradeTests.test_failure_stops_next_phase_and_resumes_same_plan',
        'validate.backup.test_backup_recovery_boundaries.StoreTests.test_rollback_window',
        'validate.versions.test_version_upgrade.VersionUpgradeTests.test_settings_before_pending',
        'validate.confirmation.configuration.test_confirmation_versions.VersionObservationTests.test_rollback_pending_source_and_restore_identity',
        'validate.versions.test_version_upgrade.VersionUpgradeTests.test_admin_copy'
    ),
    'O11-02': 'validate.versions.test_version_upgrade.VersionUpgradeTests.test_range_minor_jump_and_missing_evidence',
    'O11-03': 'validate.versions.test_version_upgrade.VersionUpgradeTests.test_download_failure_and_tampered_cache',
    'O11-07': 'validate.versions.test_version_upgrade.VersionUpgradeTests.test_confirmation_decline_stops_before_backup',

    'O02-21': 'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_music_password_updates_client_secret_without_nas_operation',
    'O02-23': 'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_password_rotation_resumes_after_fifth_host_failure',
    'R05-03': 'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_busy_repository_switch_never_reaches_git_or_remote',
    'N03-03': 'validate.maintenance.test_cifs_notifications.CifsAndFailureNotificationTests.test_failures_before_start_notify_and_preserve_original',
    'N03-04': 'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_waiting_update_notifies_and_keeps_pending_hosts',
    'N03-05': 'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_low_space_notifies_before_any_archive',
    'N03-06': 'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_recovered_notice_requires_successful_recovery',
    'M10-01': (
        'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_changed_bedrock_address_finishes_and_removes_temporary_data',
        'validate.game.minecraft.test_bedrock_address.BedrockAddressTests.test_lookup_gap',
        'validate.game.minecraft.test_bedrock_address.BedrockAddressTests.test_unchanged_address_does_not_stop_or_write'
    ),
    'M10-02': (
        'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_busy_bedrock_timer_defers_without_mutating_game',
        'validate.game.minecraft.test_bedrock_address.BedrockAddressTests.test_lookup_gap'
    ),
    'R06-04': 'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_disabled_operation_notice_makes_no_connection',
    'H02-02': 'validate.bootstrap.test_proxmox.ProxmoxTests.test_used_disk_never_becomes_an_osd',
    'H02-03': 'validate.bootstrap.test_proxmox.ProxmoxTests.test_vm_is_not_created_over_another_one',
    'H06': 'validate.bootstrap.test_proxmox.ProxmoxTests.test_protected_host_loss_keeps_rollback_scheduled',
    'M01-03': 'validate.backup.test_backup_recovery_boundaries.RestoreAndResourceTests.test_foreign_resource_datapack_never_overwritten',
    'O01-02': (
        'validate.backup.test_backup_recovery_boundaries.RestoreAndResourceTests.test_settings_entry_accepts_routine_changes_and_refuses_topology',
        'validate.maintenance.test_update_operations.UpdateTests.test_expiry_change',
        'validate.network.test_homepage_network.HomepageNetworkTests.test_protected_change'
    ),
    'O01-03': 'validate.security.test_credentials.CredentialTests.test_changes_reject_network_user_identity_weak_or_newline_before_mutation',
    'N03-07': (
        'validate.maintenance.test_cifs_notifications.CifsAndFailureNotificationTests.test_failures_before_start_notify_and_preserve_original',
        'validate.security.test_security_health.SecurityHealthTests.test_pending_delivery',
        'validate.maintenance.test_health_warnings.WarningTests.test_displaced_warnings'
    ),
    'B07-02': (
        'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_capacity_stops_before_archive',
        'validate.backup.test_backup_recovery_boundaries.StoreTests.test_cleanup_below_limit',
        'validate.backup.test_backup_recovery_boundaries.StoreTests.test_prune_full_under_limit'
    ),
    'W08-01': 'validate.network.test_publication.PublicationTests.test_rehearsal_only_writes_private_preview',
    'W08-02': (
        'validate.network.test_publication.PublicationTests.test_game_failure_still_closes_web',
        'validate.network.test_publication.PublicationTests.test_reconnected',
        'validate.network.test_publication.PublicationTests.test_stop_preflight',
        'validate.network.test_timed_publication.TimedPublicationTests.test_retry_notification',
        'validate.network.test_publication.PublicationTests.test_stop_deadlines',
        'validate.network.test_publication.PublicationTests.test_stop_budget',
        'validate.network.test_publication.PublicationTests.test_early_stop',
        'validate.network.test_publication.PublicationTests.test_parallel_stop',
        'validate.network.test_publication_cleanup.TunnelRetryTests.test_retry',
        'validate.network.test_publication_cleanup.TunnelRetryTests.test_pending',
        'validate.network.test_publication.PublicationTests.test_game_open_failure_invokes_both_closures',
        'validate.security.test_node_guard.NodeGuardTests.test_game_remote_closure',
        'validate.network.test_publication.PublicationTests.test_pending_tunnel',
        'validate.network.test_publication.PublicationTests.test_stop_cycle',
        'validate.network.test_homepage_access.HomepageAccessTests.test_publication_identity',
        'validate.network.test_homepage_access.HomepageAccessTests.test_resume_stop',
        'validate.network.test_publication.PublicationTests.test_stop_combinations',
        'validate.network.test_timed_publication.TimedPublicationTests.test_finish_notice',
        'validate.confirmation.external.test_confirmation_external.ExternalTests.test_emergency_stop',
        'validate.confirmation.external.test_confirmation_external.ExternalTests.test_resend_emergency'
    ),
    'N01-02': 'validate.maintenance.test_update_operations.HealthTests.test_disk_threshold_empty_and_invalid_responses',
    'N01-03': (
        'validate.maintenance.test_update_operations.HealthTests.test_health_all_failures_stop_without_treating_them_as_success',
        'validate.network.test_monitoring_boundaries.MonitoringBoundaryTests.test_web_names'
    ),
    'N01-04': (
        'validate.maintenance.test_update_operations.HealthTests.test_disk_threshold_empty_and_invalid_responses',
        'validate.network.test_monitoring_boundaries.MonitoringBoundaryTests.test_ceph_missing',
        'validate.network.test_monitoring_boundaries.MonitoringBoundaryTests.test_cluster_votes'
    ),
    'N05-03': (
        'validate.maintenance.test_control_watch.WatchTests.test_incidents',
        'validate.maintenance.test_control_watch.WatchTests.test_loop',
        'validate.maintenance.test_control_watch.WatchTests.test_corrupt_status',
        'validate.maintenance.test_control_watch.WatchTests.test_health_warning',
        'validate.maintenance.test_control_watch.WatchTests.test_health_continues',
        'validate.maintenance.test_control_watch.WatchTests.test_probes',
        'validate.maintenance.test_control_watch.WatchTests.test_planned',
        'validate.maintenance.test_control_watch.WatchTests.test_delivery',
        'validate.maintenance.test_control_watch.WatchTests.test_deployment'
    ),
    'N04-02': 'validate.backup.test_backup_recovery_boundaries.LockTests.test_concurrent_start_waits_until_prior_operation_releases',
    'B06-01': 'validate.backup.test_backup.BackupTargetTests.test_backup_failure_resumes_apps_and_never_marks_incomplete_generation_complete',
    'B06-02': 'validate.backup.test_backup_recovery_boundaries.RecoveryTests.test_forced_process_exit_recovers_from_disk_without_memory_state',
    'B06-03': 'validate.backup.test_backup_recovery_boundaries.RecoveryTests.test_one_failed_readiness_does_not_leave_other_apps_or_sync_paused',
    'B07-01': 'validate.backup.test_backup_recovery_boundaries.StoreTests.test_music_is_checked_read_only_and_excluded_from_backup_inventory',
    'B07-03': 'validate.backup.test_backup_recovery_boundaries.StoreTests.test_old_cluster_is_read_only_even_with_missing_generation',
    'B07-04': 'validate.backup.test_backup_recovery_boundaries.StoreTests.test_dedicated_folder_symlink_is_refused_before_any_write',
    'B07-05': 'validate.backup.test_backup_recovery_boundaries.StoreTests.test_unmount_failure_is_not_accepted_for_reboot',
    'O03-02': (
        'validate.maintenance.test_update_operations.UpdateTests.test_scheduled_protected_reboots_are_held_while_other_nodes_finish',
        'validate.maintenance.test_update_operations.UpdateTests.test_held_boot',
        'validate.maintenance.test_update_operations.UpdateTests.test_settle_wait',
        'validate.maintenance.test_update_operations.UpdateTests.test_changed_boot'
    ),
    'O03-03': 'validate.maintenance.test_update_operations.UpdateTests.test_package_failure_prevents_next_node_and_uncordon',
    'O11-04': (
        'validate.crosscutting.test_document_contracts.DocumentContractTests.test_asset_digest_rejects_untrusted_downloads',
        'validate.versions.test_version_upgrade.VersionUpgradeTests.test_chart_swap',
        'validate.versions.test_version_upgrade.VersionUpgradeTests.test_chart_delivery'
    ),
    'O11-09': (
        'validate.crosscutting.test_rollout.RolloutTests.test_publication_multidocument_sealed_does_not_hide_raw_secret',
        'validate.crosscutting.test_rollout.RolloutTests.test_secret_examples'
    ),
    'S04-01': 'validate.core.test_private_output.PrivateOutputTests.test_failure_record_redacts_values_and_retains_task_and_no_log',
    'S04-02': 'validate.core.test_private_output.PrivateOutputTests.test_public_fields_are_explicit_and_unknown_fields_fail_closed',
    'S05-01': 'validate.security.test_password_policy.PasswordPolicyTests.test_distinct_and_duplicate',
    'S05-02': 'validate.security.test_password_policy.PasswordPolicyTests.test_distinct_and_duplicate',
    'S06-01': 'validate.security.test_password_policy.PasswordPolicyTests.test_root_fallback_and_key_only',
    'S06-02': 'validate.security.test_password_policy.PasswordPolicyTests.test_root_fallback_and_key_only',
    'S06-03': 'validate.security.test_password_policy.PasswordPolicyTests.test_root_fallback_and_key_only',
    'S06-04': 'validate.security.test_password_policy.PasswordPolicyTests.test_root_fallback_and_key_only',
    'S06-05': 'validate.security.test_password_policy.PasswordPolicyTests.test_root_fallback_and_key_only',
    'S06-06': 'validate.security.test_ssh_keys.SshKeyTests.test_key_only_server_asks_for_one_public_line',
    'S06-07': 'validate.bootstrap.test_proxmox.ProxmoxTests.test_root_passwords_are_not_handed_over',
    'R03-01': 'validate.bootstrap.test_orchestrate.OrchestrationTests.test_order_and_failure_stop',
    'R03-02': 'validate.bootstrap.test_orchestrate.OrchestrationTests.test_only_planned_controller_reboot_resumes',
    'R04-02': (
        'validate.backup.test_backup_recovery_boundaries.StoreTests.test_old_cluster_is_read_only_even_with_missing_generation',
        'validate.backup.test_restore_lifecycle.RetiredBackupTests.test_daily_rehearsal'
    ),
    'R05-02': (
        'validate.core.test_private_output.RepositorySyncTests.test_private_move_recovers_interrupted_renames_without_old_copies',
        'validate.backup.test_backup_recovery_boundaries.StoreTests.test_old_copies',
        'validate.core.test_private_output.RepositorySyncTests.test_only_nine_targets_controller_last_and_stop_on_failure'
    ),
    'R06-01': 'validate.maintenance.test_optional_services.OptionalTests.test_real_manifests_all_combinations',
    'R06-02': 'validate.maintenance.test_optional_services.OptionalTests.test_real_manifests_all_combinations',
    'R06-03': (
        'validate.maintenance.test_optional_services.OptionalTests.test_real_manifests_all_combinations',
        'validate.maintenance.test_optional_services.OptionalTests.test_music_weekly',
        'validate.maintenance.test_optional_services.OptionalTests.test_music_disabled_authentication',
        'validate.confirmation.recovery.test_confirmation_operational_failures.OperationalFailureTests.test_music_disabled_restore_evidence',
        'validate.confirmation.run.test_confirmation_suite.SuiteTests.test_disabled_music_screen',
        'validate.confirmation.external.test_confirmation_external.ExternalTests.test_closed_without_music'
    )
}


######################################################################################################################################################
# run 関数
# テストの欠落、skip、失敗を全て不合格にし、詳細出力は捨てる。
######################################################################################################################################################
def run(numbers, *, supplements=False):
    folder = str(HERE / 'validate')
    if folder not in sys.path:
        sys.path.append(folder)
    answers = {}
    cache = {}
    for number in numbers:
        name = SUPPLEMENTS.get(number) if supplements else SCENARIOS.get(number) or EXERCISES.get(number)
        if not name:
            continue
        if name not in cache:
            loader = unittest.TestLoader()
            suite = loader.loadTestsFromNames(name) if isinstance(name, tuple) else loader.loadTestsFromName(name)
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                result = unittest.TextTestRunner(stream=output).run(suite)
            cache[name] = not loader.errors and result.testsRun > 0 and result.wasSuccessful() and not result.skipped and not result.expectedFailures
        answers[number] = {'status': 'OK' if cache[name] else 'NG', 'reason': '隔離した模擬検査。実機の故障は起こしていません', 'evidence': name}
    return answers
