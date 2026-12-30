/*
######################################################################################################################################################
# ファイル   : LogWriter.java
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
package com.gamer_iris.logging;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Objects;
import java.util.concurrent.locks.ReentrantLock;
import java.util.logging.Logger;

/**
 * Bukkit非依存のthread-safeなログ書き込みユーティリティ
 */
public class LogWriter {

    private static final DateTimeFormatter DATE_FORMAT = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");
    private static final ReentrantLock IO_LOCK = new ReentrantLock();
    private static volatile State state;

    /**
     * ログ出力先とフォールバック用ロガーを保持
     *
     * @param logDir ログ出力先フォルダ
     * @param logger フォールバック用ロガー
     */
    private record State(Path logDir, Logger logger) {
    }

    /**
     * ログ出力に必要な情報を初期化
     *
     * @param dataFolder プラグインのデータフォルダ
     * @param logger     フォールバック用ロガー
     */
    public static void init(Path dataFolder, Logger logger) {
        state = new State(Objects.requireNonNull(dataFolder, "dataFolder").resolve("logs"),
            Objects.requireNonNull(logger, "logger"));
    }

    /**
     * INFOログへメッセージを出力
     *
     * @param message 出力するメッセージ
     */
    public static void writeInfo(String message) {
        write("info.log", "[INFO] ", message, null);
    }

    /**
     * WARNログへメッセージを出力
     *
     * @param message 出力するメッセージ
     */
    public static void writeWarn(String message) {
        write("warn.log", "[WARN] ", message, null);
    }

    /**
     * ERRORログへメッセージと例外情報を出力
     *
     * @param message   出力するメッセージ
     * @param throwable 出力する例外
     */
    public static void writeError(String message, Throwable throwable) {
        write("error.log", "[ERROR] ", message, throwable);
    }

    /**
     * ログ出力先フォルダを取得
     *
     * @return ログ出力先フォルダ
     */
    static Path logDir() {
        return current().logDir();
    }

    /**
     * フォールバック用ロガーを取得
     *
     * @return フォールバック用ロガー
     */
    static Logger logger() {
        return current().logger();
    }

    /**
     * ログ入出力の排他制御ロックを取得
     *
     * @return 排他制御ロック
     */
    static ReentrantLock ioLock() {
        return IO_LOCK;
    }

    /**
     * 指定されたログファイルへ内容を追記
     *
     * @param fileName  出力先ファイル名
     * @param level     ログレベル文字列
     * @param message   出力するメッセージ
     * @param throwable 出力する例外 nullの場合は例外情報を出力しない
     */
    private static void write(String fileName, String level, String message, Throwable throwable) {
        State current = current();
        IO_LOCK.lock();
        try {
            Files.createDirectories(current.logDir());
            StringBuilder output = new StringBuilder()
                .append(LocalDateTime.now().format(DATE_FORMAT)).append(' ')
                .append(level).append(message).append(System.lineSeparator());
            if (throwable != null) {
                // JDBC例外の本文には接続情報が含まれうるため、種類だけを残す。
                output.append("Caused by: ").append(throwable.getClass().getName()).append(System.lineSeparator());
                for (StackTraceElement element : throwable.getStackTrace()) {
                    output.append("\tat ").append(element).append(System.lineSeparator());
                }
            }
            Files.writeString(current.logDir().resolve(fileName), output, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        } catch (IOException e) {
            current.logger().severe("ログの書き込みに失敗しました: " + e.getMessage());
        } finally {
            IO_LOCK.unlock();
        }
    }

    /**
     * 初期化済みのログ設定を取得
     *
     * @return ログ設定
     * @throws IllegalStateException 初期化されていない場合
     */
    private static State current() {
        State current = state;
        if (current == null) {
            throw new IllegalStateException("LogWriter が初期化されていません。");
        }
        return current;
    }
}
