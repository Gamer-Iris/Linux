/*
######################################################################################################################################################
# ファイル   : LogRotator.java
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
package com.gamer_iris.logging;

import com.gamer_iris.Main;
import com.gamer_iris.config.ConfigManager;
import org.bukkit.Bukkit;
import org.bukkit.plugin.Plugin;
import org.bukkit.scheduler.BukkitScheduler;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.concurrent.locks.ReentrantLock;
import java.util.stream.Stream;

/**
 * ログファイルのローテーションを管理するクラス
 */
public class LogRotator {

    private static final DateTimeFormatter SUFFIX_FORMAT = DateTimeFormatter.ofPattern("yyyyMMdd_HHmmss");
    private static final String[] TARGET_FILES = { "info.log", "warn.log", "error.log" };

    /**
     * ログローテーションの定期実行を開始
     */
    public static void start() {
        Plugin plugin = Main.getInstance();
        BukkitScheduler scheduler = Bukkit.getScheduler();
        long intervalTicks = ConfigManager.getLogRotationHours() * 60L * 60L * 20L;
        scheduler.runTaskTimerAsynchronously(plugin, LogRotator::rotateLogs, intervalTicks, intervalTicks);
    }

    /**
     * 対象ログをローテーションし保持期限を超えたログを削除
     */
    public static void rotateLogs() {
        Path logDir = LogWriter.logDir();
        ReentrantLock lock = LogWriter.ioLock();
        lock.lock();
        try {
            if (!Files.isDirectory(logDir)) {
                return;
            }
            String timestamp = LocalDateTime.now().format(SUFFIX_FORMAT);
            for (String fileName : TARGET_FILES) {
                Path original = logDir.resolve(fileName);
                if (!Files.exists(original)) {
                    continue;
                }
                Path rotated = logDir.resolve(fileName.replace(".log", "_" + timestamp + ".log"));
                try {
                    Files.move(original, rotated, StandardCopyOption.REPLACE_EXISTING);
                    LogWriter.writeInfo(fileName + " をローテートしました: " + rotated.getFileName());
                } catch (IOException e) {
                    LogWriter.logger().warning("ログローテーションに失敗: " + e.getMessage());
                }
            }
            deleteOldLogs(logDir);
        } finally {
            lock.unlock();
        }
    }

    /**
     * 保持期限を超えたローテーション済みログを削除
     *
     * @param logDir ログ出力先フォルダ
     */
    private static void deleteOldLogs(Path logDir) {
        long cutoff = System.currentTimeMillis()
            - (ConfigManager.getLogRetentionDays() * 24L * 60L * 60L * 1000L);
        try (Stream<Path> files = Files.list(logDir)) {
            files.filter(path -> path.getFileName().toString()
                .matches("(info|warn|error)_\\d{8}_\\d{6}\\.log"))
                .filter(path -> lastModified(path) < cutoff)
                .forEach(LogRotator::deleteOldLog);
        } catch (IOException e) {
            LogWriter.logger().warning("古いログの確認に失敗: " + e.getMessage());
        }
    }

    /**
     * ファイルの最終更新日時を取得
     *
     * @param path 対象ファイル
     * @return 最終更新日時のエポックミリ秒 取得失敗時はLong.MAX_VALUE
     */
    private static long lastModified(Path path) {
        try {
            return Files.getLastModifiedTime(path).toMillis();
        } catch (IOException e) {
            LogWriter.logger().warning("ログ更新日時の取得に失敗: " + e.getMessage());
            return Long.MAX_VALUE;
        }
    }

    /**
     * 保持期限を超えたログファイルを削除
     *
     * @param path 削除対象ファイル
     */
    private static void deleteOldLog(Path path) {
        try {
            if (Files.deleteIfExists(path)) {
                LogWriter.writeInfo("古いログを削除しました: " + path.getFileName());
            }
        } catch (IOException e) {
            LogWriter.logger().warning("古いログの削除に失敗: " + e.getMessage());
        }
    }
}
