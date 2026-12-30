/*
######################################################################################################################################################
# ファイル   : LogWriterTest.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.logging;

import org.junit.jupiter.api.*;
import org.junit.jupiter.api.io.TempDir;
import java.io.*;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.logging.Logger;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.Mockito.*;

/**
 * LogWriter のユニットテストクラス
 */
class LogWriterTest {

    @TempDir
    static Path tempDir;

    private static File dataFolder;

    /**
     * ログ出力フォルダの初期化
     */
    @BeforeEach
    void setup() {
        dataFolder = tempDir.toFile();
        LogWriter.init(tempDir, Logger.getLogger("LogWriterTest"));
    }

    /**
     * コンストラクタカバレッジテスト
     */
    @Test
    void testLogWriterConstructor_CoverageOnly() {
        new LogWriter();
    }

    /**
     * 未初期化なら例外で止まり、OSの一時領域へ暗黙のログを作らないことの確認
     */
    @Test
    void testUninitializedAccessFailsFastAndDoesNotUseOsTempFallback() throws Exception {
        var state = LogWriter.class.getDeclaredField("state");
        state.setAccessible(true);
        state.set(null, null);
        Path implicit = Path.of(System.getProperty("java.io.tmpdir"), "greetmate-logs");
        long before = Files.exists(implicit) ? Files.getLastModifiedTime(implicit).toMillis() : -1L;
        try {
            assertThrows(IllegalStateException.class, () -> LogWriter.writeInfo("must fail"));
            assertThrows(IllegalStateException.class, LogWriter::logDir);
            assertThrows(IllegalStateException.class, LogWriter::logger);
            long after = Files.exists(implicit) ? Files.getLastModifiedTime(implicit).toMillis() : -1L;
            assertEquals(before, after);
        } finally {
            LogWriter.init(tempDir, Logger.getLogger("LogWriterTest"));
        }
    }

    /**
     * INFOログ出力が成功する場合
     */
    @Test
    void testWriteInfo() throws IOException {
        String msg = "これはINFOログです";
        LogWriter.writeInfo(msg);
        File file = new File(dataFolder, "logs/info.log");
        assertTrue(file.exists());
        List<String> lines = Files.readAllLines(file.toPath());
        assertTrue(lines.get(lines.size() - 1).contains("[INFO] " + msg));
    }

    /**
     * WARNログ出力が成功する場合
     */
    @Test
    void testWriteWarn() throws IOException {
        String msg = "これはWARNログです";
        LogWriter.writeWarn(msg);
        File file = new File(dataFolder, "logs/warn.log");
        assertTrue(file.exists());
        List<String> lines = Files.readAllLines(file.toPath());
        assertTrue(lines.get(lines.size() - 1).contains("[WARN] " + msg));
    }

    /**
     * Throwable付きでERRORログ出力が成功する場合
     */
    @Test
    void testWriteError_WithThrowable() throws IOException {
        String msg = "これはERRORログです";
        Throwable throwable = new RuntimeException("テストエラー");
        LogWriter.writeError(msg, throwable);
        File file = new File(dataFolder, "logs/error.log");
        assertTrue(file.exists());
        List<String> lines = Files.readAllLines(file.toPath());
        assertTrue(lines.stream().anyMatch(line -> line.contains("[ERROR] " + msg)));
        assertTrue(lines.stream().anyMatch(line -> line.contains("Caused by: java.lang.RuntimeException")));
        assertTrue(lines.stream().noneMatch(line -> line.contains("テストエラー")));
    }

    /**
     * IOException発生時にログがBukkit Loggerに出力される場合（Main取得成功）
     */
    @Test
    void testWriteError_WhenIOExceptionOccurs() throws Exception {
        Logger logger = mock(Logger.class);
        Path blocker = tempDir.resolve("not-a-directory");
        Files.writeString(blocker, "block");
        LogWriter.init(blocker, logger);
        LogWriter.writeError("IOExceptionテスト", null);
        verify(logger).severe(contains("ログの書き込みに失敗しました"));
    }

    /**
     * IOException発生時にMainがnullの場合
     */
    @Test
    void testWriteError_WhenIOExceptionOccursAndMainIsNull() throws Exception {
        Path independent = tempDir.resolve("independent");
        LogWriter.init(independent, Logger.getLogger("independent"));
        LogWriter.writeError("IOException & null Main テスト", null);
        assertTrue(Files.exists(independent.resolve("logs/error.log")));
    }

    /**
     * Mainインスタンス取得時に例外が発生する場合
     */
    @Test
    void testWriteError_WhenMainIsNull() {
        LogWriter.init(tempDir.resolve("main-unavailable"), Logger.getLogger("main-unavailable"));
        LogWriter.writeError("テストメッセージ", null);
        assertTrue(Files.exists(tempDir.resolve("main-unavailable/logs/error.log")));
    }

    /**
     * 4つのthreadが25件ずつ同時に書いても、100件全ての行が欠けずに残ることの確認
     */
    @Test
    void testConcurrentWrites_AreComplete() throws Exception {
        Path concurrent = tempDir.resolve("concurrent");
        LogWriter.init(concurrent, Logger.getLogger("concurrent"));
        int threads = 4;
        int writesPerThread = 25;
        java.util.concurrent.ExecutorService executor = java.util.concurrent.Executors.newFixedThreadPool(threads);
        try {
            java.util.List<java.util.concurrent.Future<?>> futures = new java.util.ArrayList<>();
            for (int thread = 0; thread < threads; thread++) {
                int id = thread;
                futures.add(executor.submit(() -> {
                    for (int index = 0; index < writesPerThread; index++) {
                        LogWriter.writeInfo("concurrent-" + id + "-" + index);
                    }
                }));
            }
            for (var future : futures) {
                future.get();
            }
        } finally {
            executor.shutdown();
            assertTrue(executor.awaitTermination(10, java.util.concurrent.TimeUnit.SECONDS));
        }
        List<String> lines = Files.readAllLines(concurrent.resolve("logs/info.log"));
        assertEquals(threads * writesPerThread, lines.size());
        assertEquals(threads * writesPerThread, lines.stream().filter(line -> line.contains("concurrent-")).count());
    }

}
