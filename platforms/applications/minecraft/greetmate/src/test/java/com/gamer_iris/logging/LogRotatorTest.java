/*
######################################################################################################################################################
# ファイル   : LogRotatorTest.java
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
import org.bukkit.scheduler.BukkitScheduler;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.io.TempDir;
import java.io.File;
import java.io.FileWriter;
import java.io.FilenameFilter;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.logging.Logger;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.*;

/**
 * LogRotator のユニットテストクラス
 */
class LogRotatorTest {

    @TempDir
    Path tempDir;

    /**
     * 各テストで使うログ保存先の一時フォルダへの初期化
     */
    @BeforeEach
    void initializeLogging() {
        LogWriter.init(tempDir, Logger.getLogger("LogRotatorTest"));
    }

    /**
     * コンストラクタのカバレッジ確認
     */
    @Test
    void testLogRotatorConstructor_CoverageOnly() {
        new LogRotator();
    }

    /**
     * ログローテーションのスケジュールが正しく設定される場合
     */
    @Test
    void testStartSchedulesTask() {
        Main plugin = mock(Main.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);

        try (
            var bukkitMock = mockStatic(Bukkit.class);
            var mainMock = mockStatic(Main.class);
            var configMock = mockStatic(ConfigManager.class)) {
            mainMock.when(Main::getInstance).thenReturn(plugin);
            bukkitMock.when(Bukkit::getScheduler).thenReturn(scheduler);
            configMock.when(ConfigManager::getLogRotationHours).thenReturn(1);

            LogRotator.start();

            verify(scheduler).runTaskTimerAsynchronously(eq(plugin), any(Runnable.class), eq(72000L), eq(72000L));
        }
    }

    /**
     * ログフォルダが存在しない場合
     */
    @Test
    void testRotateLogs_LogDirDoesNotExist() {
        Main pluginMock = mock(Main.class);
        when(pluginMock.getDataFolder()).thenReturn(tempDir.toFile());

        try (var mainMock = mockStatic(Main.class)) {
            mainMock.when(Main::getInstance).thenReturn(pluginMock);

            File logDir = new File(tempDir.toFile(), "logs");
            assertFalse(logDir.exists());

            LogRotatorTestable.callRotateLogs();
        }
    }

    /**
     * ログファイルが正常にローテートされる場合
     */
    @Test
    void testRotateLogs_MovesFilesCorrectly() throws Exception {
        File logDir = new File(tempDir.toFile(), "logs");
        assertTrue(logDir.mkdirs());

        File infoLog = new File(logDir, "info.log");
        try (FileWriter writer = new FileWriter(infoLog)) {
            writer.write("テストログ");
        }

        Main pluginMock = mock(Main.class);
        when(pluginMock.getDataFolder()).thenReturn(tempDir.toFile());

        try (
            var mainMock = mockStatic(Main.class);
            var configMock = mockStatic(ConfigManager.class)) {
            mainMock.when(Main::getInstance).thenReturn(pluginMock);
            configMock.when(ConfigManager::getLogRetentionDays).thenReturn(30);

            LogRotatorTestable.callRotateLogs();

            File[] rotated = logDir.listFiles((_, name) -> name.matches("info_\\d{8}_\\d{6}\\.log"));
            assertNotNull(rotated);
            assertTrue(rotated.length >= 1);
            assertTrue(infoLog.exists());

            assertTrue(Files.readString(logDir.toPath().resolve("info.log"))
                .contains("info.log をローテートしました"));
        }
    }

    /**
     * IOException が発生した場合
     */
    @Test
    void testRotateLogs_WhenIOExceptionOccurs() {
        File logDir = new File(tempDir.toFile(), "logs");
        assertTrue(logDir.mkdirs());

        File infoLog = new File(logDir, "info.log");
        try (FileWriter writer = new FileWriter(infoLog)) {
            writer.write("テストログ");
        } catch (IOException e) {
            fail("ログファイル作成に失敗: " + e.getMessage());
        }

        Main pluginMock = mock(Main.class);
        when(pluginMock.getDataFolder()).thenReturn(tempDir.toFile());

        Logger logger = mock(Logger.class);
        LogWriter.init(tempDir, logger);
        try (
            var mainMock = mockStatic(Main.class);
            var filesMock = mockStatic(Files.class, CALLS_REAL_METHODS);
            var configMock = mockStatic(ConfigManager.class)) {
            mainMock.when(Main::getInstance).thenReturn(pluginMock);
            configMock.when(ConfigManager::getLogRetentionDays).thenReturn(30);
            filesMock.when(() -> Files.move(any(), any(), any())).thenThrow(new IOException("ローテート失敗テスト"));

            LogRotatorTestable.callRotateLogs();

            verify(logger).warning(contains("ログローテーションに失敗"));
        }
    }

    /**
     * 古いログファイルが削除される場合
     */
    @Test
    void testDeleteOldLogs_RemovesOldFiles() throws Exception {
        File logDir = new File(tempDir.toFile(), "logs");
        assertTrue(logDir.mkdirs());

        File oldLog = new File(logDir, "info_20000101_000000.log");
        assertTrue(oldLog.createNewFile());
        oldLog.setLastModified(System.currentTimeMillis() - (100L * 24 * 60 * 60 * 1000));

        Main pluginMock = mock(Main.class);
        when(pluginMock.getDataFolder()).thenReturn(tempDir.toFile());

        try (
            var mainMock = mockStatic(Main.class);
            var configMock = mockStatic(ConfigManager.class)) {
            mainMock.when(Main::getInstance).thenReturn(pluginMock);
            configMock.when(ConfigManager::getLogRetentionDays).thenReturn(30);

            LogRotatorTestable.callRotateLogs();

            assertFalse(oldLog.exists());
            assertTrue(Files.readString(logDir.toPath().resolve("info.log"))
                .contains("古いログを削除しました"));
        }
    }

    /** Files.list対象フォルダが存在せず、一覧取得に失敗する場合 */
    @Test
    void testDeleteOldLogs_WhenDirectoryListingFails() {
        Main pluginMock = mock(Main.class);
        when(pluginMock.getDataFolder()).thenReturn(tempDir.toFile());

        File logDir = mock(File.class);
        when(logDir.listFiles(any(FilenameFilter.class))).thenReturn(null);

        try (
            var mainMock = mockStatic(Main.class);
            var configMock = mockStatic(ConfigManager.class)) {
            mainMock.when(Main::getInstance).thenReturn(pluginMock);
            configMock.when(ConfigManager::getLogRetentionDays).thenReturn(30);

            LogRotatorTestable.callDeleteOldLogs(tempDir.resolve("missing"));
        }
    }

    /**
     * ログファイル削除に失敗した場合
     */
    @Test
    void testDeleteOldLogs_DeleteFails() throws Exception {
        File logDir = new File(tempDir.toFile(), "logs");
        assertTrue(logDir.mkdirs());

        File undeletableLog = new File(logDir, "info_20000101_000000.log");
        assertTrue(undeletableLog.createNewFile());
        undeletableLog.setLastModified(System.currentTimeMillis() - (100L * 24 * 60 * 60 * 1000));

        Main pluginMock = mock(Main.class);
        when(pluginMock.getDataFolder()).thenReturn(tempDir.toFile());

        Logger logger = mock(Logger.class);
        LogWriter.init(tempDir, logger);
        try (
            var mainMock = mockStatic(Main.class);
            var configMock = mockStatic(ConfigManager.class);
            var filesMock = mockStatic(Files.class, CALLS_REAL_METHODS)) {
            mainMock.when(Main::getInstance).thenReturn(pluginMock);
            configMock.when(ConfigManager::getLogRetentionDays).thenReturn(30);

            filesMock.when(() -> Files.deleteIfExists(any(Path.class)))
                .thenThrow(new IOException("delete failed"));
            LogRotatorTestable.callDeleteOldLogs(logDir.toPath());
            verify(logger).warning(contains("古いログの削除に失敗"));
        }
    }

    /**
     * 更新日時を取得できない場合は最大値を返し、誤って古いと判定しないことの確認
     */
    @Test
    void testLastModified_WhenReadFails() throws Exception {
        Logger logger = mock(Logger.class);
        LogWriter.init(tempDir, logger);
        Path path = tempDir.resolve("unreadable.log");
        try (var files = mockStatic(Files.class, CALLS_REAL_METHODS)) {
            files.when(() -> Files.getLastModifiedTime(path)).thenThrow(new IOException("read failed"));
            assertEquals(Long.MAX_VALUE, LogRotatorTestable.callLastModified(path));
            verify(logger).warning(contains("ログ更新日時の取得に失敗"));
        }
    }

    /**
     * 既に消えたログの削除を繰り返しても例外にならないことの確認
     */
    @Test
    void testDeleteOldLog_WhenFileAlreadyMissing() throws Exception {
        Path missing = tempDir.resolve("missing-old.log");
        try (var files = mockStatic(Files.class, CALLS_REAL_METHODS)) {
            files.when(() -> Files.deleteIfExists(missing)).thenReturn(false);
            LogRotatorTestable.callDeleteOldLog(missing);
            assertFalse(Files.exists(missing));
        }
    }

    /**
     * ログローテーション処理を直接実行するためのヘルパークラス
     */
    static class LogRotatorTestable extends LogRotator {

        /**
         * rotateLogs メソッドの呼び出し
         */
        static void callRotateLogs() {
            LogRotator.rotateLogs();
        }

        /**
         * deleteOldLogs メソッドの呼び出し
         * 
         * @param logDir ログフォルダ
         */
        static void callDeleteOldLogs(Path logDir) {
            try {
                java.lang.reflect.Method method = LogRotator.class.getDeclaredMethod("deleteOldLogs", Path.class);
                method.setAccessible(true);
                method.invoke(null, logDir);
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        }

        /**
         * 取得失敗時の戻り値を調べるための、非公開の時刻取得処理の呼び出し
         *
         * @param path 時刻を調べるファイル
         * @return 更新時刻、取得失敗時はLong.MAX_VALUE
         */
        static long callLastModified(Path path) {
            try {
                var method = LogRotator.class.getDeclaredMethod("lastModified", Path.class);
                method.setAccessible(true);
                return (long) method.invoke(null, path);
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        }

        /**
         * 削除失敗時の動作を調べるための、非公開ログ削除処理の呼び出し
         *
         * @param path 削除対象のログ
         */
        static void callDeleteOldLog(Path path) {
            try {
                var method = LogRotator.class.getDeclaredMethod("deleteOldLog", Path.class);
                method.setAccessible(true);
                method.invoke(null, path);
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        }
    }

}
