/*
######################################################################################################################################################
# ファイル   : ErrorHandler.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.exception;

import com.gamer_iris.logging.LogWriter;
import org.bukkit.Server;
import org.bukkit.plugin.Plugin;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 致命的なエラー発生時の処理を行うハンドラークラス
 */
public class ErrorHandler {

    private static final AtomicBoolean disableScheduled = new AtomicBoolean();

    /**
     * プラグイン内で発生した致命的なエラーを処理し、プラグインを無効化
     * 
     * @param plugin    対象プラグイン
     * @param message   表示用メッセージ
     * @param throwable 原因エラー
     */
    public static void handleCriticalError(Plugin plugin, String message, Throwable throwable) {
        String fullMessage = "[Greetmate] 重大エラー: " + message;
        LogWriter.writeError(fullMessage, throwable);
        if (!disableScheduled.compareAndSet(false, true)) {
            return;
        }
        Server server = plugin.getServer();
        Runnable disableTask = () -> {
            try {
                server.getPluginManager().disablePlugin(plugin);
            } finally {
                disableScheduled.set(false);
            }
        };
        if (server.isPrimaryThread()) {
            disableTask.run();
        } else {
            try {
                server.getScheduler().runTask(plugin, disableTask);
            } catch (RuntimeException e) {
                disableScheduled.set(false);
                throw e;
            }
        }
    }

}
