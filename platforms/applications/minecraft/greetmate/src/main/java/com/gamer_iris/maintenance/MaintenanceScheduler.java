/*
######################################################################################################################################################
# ファイル   : MaintenanceScheduler.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.maintenance;

import com.gamer_iris.Main;
import com.gamer_iris.config.ConfigManager;
import com.gamer_iris.logging.LogWriter;
import com.gamer_iris.notification.NotificationDispatcher;
import org.bukkit.Bukkit;
import org.bukkit.entity.Player;
import org.bukkit.plugin.Plugin;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 定期メンテナンス処理を実行するスケジューラークラス
 */
public class MaintenanceScheduler {

    private static final AtomicBoolean maintenanceRunning = new AtomicBoolean();
    private static final AtomicBoolean cleanupRunning = new AtomicBoolean();

    /**
     * 定期メンテナンス、クリーンアップの定期実行を設定
     */
    public static void start() {
        Plugin plugin = Main.getInstance();

        long syncIntervalTicks = ConfigManager.getSyncIntervalSeconds() * 20L;
        long cleanupIntervalTicks = ConfigManager.getCleanupIntervalHours() * 60L * 60L * 20L;

        Bukkit.getScheduler().runTaskTimer(plugin, () -> scheduleMaintenance(plugin), 0L,
            syncIntervalTicks);

        Bukkit.getScheduler().runTaskTimerAsynchronously(plugin, MaintenanceScheduler::scheduleCleanup,
            cleanupIntervalTicks, cleanupIntervalTicks);
    }

    /**
     * メインスレッドでオンラインプレイヤーをsnapshotし、DB処理を非同期実行
     *
     * @param plugin プラグイン実体
     */
    static void scheduleMaintenance(Plugin plugin) {
        if (!maintenanceRunning.compareAndSet(false, true)) {
            LogWriter.writeWarn("[Greetmate] 前回の定期メンテナンス処理が実行中のためスキップします。");
            return;
        }
        try {
            List<OnlinePlayerSnapshot> players = snapshotOnlinePlayers();
            Bukkit.getScheduler().runTaskAsynchronously(plugin, () -> performMaintenance(plugin, players));
        } catch (RuntimeException e) {
            maintenanceRunning.set(false);
            throw e;
        }
    }

    /**
     * BukkitのPlayer実体から非依存データだけをメインスレッドでsnapshot
     *
     * @return オンラインプレイヤー情報一覧
     */
    static List<OnlinePlayerSnapshot> snapshotOnlinePlayers() {
        List<OnlinePlayerSnapshot> players = new ArrayList<>();
        for (Player onlinePlayer : Bukkit.getOnlinePlayers()) {
            Player player = Objects.requireNonNull(
                onlinePlayer,
                "Bukkit.getOnlinePlayers() returned a null player");
            players.add(new OnlinePlayerSnapshot(player.getUniqueId(), player.getName()));
        }
        return List.copyOf(players);
    }

    /**
     * 定期メンテナンス処理を実行
     *
     * @param plugin  プラグイン実体
     * @param players オンラインプレイヤー情報一覧
     */
    static void performMaintenance(Plugin plugin, List<OnlinePlayerSnapshot> players) {
        try {
            LogWriter.writeInfo("[Greetmate] 定期メンテナンス処理を開始します...");
            BanProcessingService.MaintenanceResult result = BanProcessingService.performMaintenance(players);
            if (!result.notifications().isEmpty()) {
                try {
                    Bukkit.getScheduler().runTask(plugin, () -> result.notifications().forEach(notification -> {
                        if (BanProcessingService.consumeIfCurrent(notification)) {
                            NotificationDispatcher.broadcastPreparedMessage(notification.message());
                        }
                    }));
                } catch (RuntimeException e) {
                    result.notifications().forEach(BanProcessingService::discardIfCurrent);
                    LogWriter.writeError("[Greetmate] BAN通知の同期task登録に失敗しました。", e);
                    throw e;
                }
            }
            LogWriter.writeInfo("[Greetmate] 定期メンテナンス処理が完了しました。");
        } finally {
            maintenanceRunning.set(false);
        }
    }

    /**
     * 使用履歴に基づくデータのクリーンアップを実行
     */
    private static void scheduleCleanup() {
        if (!cleanupRunning.compareAndSet(false, true)) {
            LogWriter.writeWarn("[Greetmate] 前回のクリーンアップ処理が実行中のためスキップします。");
            return;
        }
        performCleanup();
    }

    /**
     * プレイヤーデータのクリーンアップを実行
     */
    private static void performCleanup() {
        try {
            LogWriter.writeInfo("[Greetmate] プレイヤーデータのクリーンアップを開始します...");
            int thresholdDays = ConfigManager.getCleanupThresholdDays();
            int deletedCount = BanProcessingService.cleanup(thresholdDays);
            LogWriter.writeInfo("[Greetmate] クリーンアップ完了。削除件数: " + deletedCount);
        } finally {
            cleanupRunning.set(false);
        }
    }

    /**
     * オンラインプレイヤーのBukkit非依存情報を保持
     *
     * @param uuid プレイヤーUUID
     * @param name プレイヤー名
     */
    record OnlinePlayerSnapshot(UUID uuid, String name) {
    }

}
