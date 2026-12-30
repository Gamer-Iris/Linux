/*
######################################################################################################################################################
# ファイル   : ErrorHandlerTest.java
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
import org.bukkit.scheduler.BukkitScheduler;
import org.bukkit.plugin.Plugin;
import org.bukkit.plugin.PluginManager;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.BeforeEach;
import static java.util.Objects.requireNonNull;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.assertThrows;

/**
 * ErrorHandler のユニットテストクラス
 */
class ErrorHandlerTest {

    /**
     * 停止予約の消去による、未予約の状態からの開始
     */
    @BeforeEach
    void resetPendingDisable() throws Exception {
        var field = ErrorHandler.class.getDeclaredField("disableScheduled");
        field.setAccessible(true);
        ((java.util.concurrent.atomic.AtomicBoolean) field.get(null)).set(false);
    }

    /**
     * コンストラクタのカバレッジ確認
     */
    @Test
    void testErrorHandlerTestConstructor_CoverageOnly() {
        new ErrorHandler();
    }

    /**
     * 致命的なエラーが発生した場合にログ出力とプラグインの無効化が行われる場合
     */
    @Test
    void testHandleCriticalError_DisablesPluginAndLogs() {
        Plugin pluginMock = mock(Plugin.class);
        PluginManager pluginManagerMock = mock(PluginManager.class);
        Server serverMock = mock(Server.class);

        when(pluginMock.getServer()).thenReturn(serverMock);
        when(serverMock.getPluginManager()).thenReturn(pluginManagerMock);
        when(serverMock.isPrimaryThread()).thenReturn(true);

        String message = "DB破損";
        Throwable cause = new RuntimeException("詳細");

        try (var logWriterMock = mockStatic(LogWriter.class)) {
            ErrorHandler.handleCriticalError(pluginMock, message, cause);

            logWriterMock.verify(() -> LogWriter.writeError(contains("重大エラー: " + message), eq(cause)), times(1));

            verify(pluginManagerMock).disablePlugin(pluginMock);
        }
    }

    /**
     * 非同期の障害では停止をschedulerへ予約し、予約task実行後だけpluginが無効になることの確認
     */
    @Test
    void testHandleCriticalError_AsyncSchedulesDisable() {
        Plugin plugin = mock(Plugin.class);
        PluginManager manager = mock(PluginManager.class);
        Server server = mock(Server.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        when(plugin.getServer()).thenReturn(server);
        when(server.getPluginManager()).thenReturn(manager);
        when(server.isPrimaryThread()).thenReturn(false);
        when(server.getScheduler()).thenReturn(scheduler);

        try (var logs = mockStatic(LogWriter.class)) {
            ErrorHandler.handleCriticalError(plugin, "async", new IllegalStateException("cause"));
            var task = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(eq(plugin), task.capture());
            verify(manager, never()).disablePlugin(any());
            requireNonNull(task.getValue()).run();
            verify(manager).disablePlugin(plugin);
            logs.verify(() -> LogWriter.writeError(contains("async"), any(IllegalStateException.class)));
        }
    }

    /**
     * schedulerの失敗後に再予約でき、未完了の予約がある間は追加予約しないことの確認
     */
    @Test
    void testHandleCriticalError_DoesNotQueueDuplicateAndRecoversFromSchedulerFailure() {
        Plugin plugin = mock(Plugin.class);
        Server server = mock(Server.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        PluginManager manager = mock(PluginManager.class);
        when(plugin.getServer()).thenReturn(server);
        when(server.getPluginManager()).thenReturn(manager);
        when(server.isPrimaryThread()).thenReturn(false);
        when(server.getScheduler()).thenReturn(scheduler);
        doThrow(new IllegalStateException("scheduler failed"))
            .doReturn(null)
            .when(scheduler).runTask(eq(plugin), any(Runnable.class));

        try (var _ = mockStatic(LogWriter.class)) {
            assertThrows(IllegalStateException.class,
                () -> ErrorHandler.handleCriticalError(plugin, "first", new RuntimeException("first")));
            ErrorHandler.handleCriticalError(plugin, "second", new RuntimeException("second"));
            ErrorHandler.handleCriticalError(plugin, "duplicate", new RuntimeException("duplicate"));
            verify(scheduler, times(2)).runTask(eq(plugin), any(Runnable.class));
            var tasks = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler, times(2)).runTask(eq(plugin), tasks.capture());
            requireNonNull(tasks.getAllValues().get(1)).run();
        }
    }

    /**
     * 非同期の停止予約中はmain threadからも重複停止せず、完了後は次の停止を許すことの確認
     */
    @Test
    void testPendingAsyncDisableBlocksMainThreadDuplicateAndAllowsNextAfterCompletion() {
        Plugin plugin = mock(Plugin.class);
        Server server = mock(Server.class);
        PluginManager manager = mock(PluginManager.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        when(plugin.getServer()).thenReturn(server);
        when(server.getPluginManager()).thenReturn(manager);
        when(server.getScheduler()).thenReturn(scheduler);
        when(server.isPrimaryThread()).thenReturn(false, true);
        try (var _ = mockStatic(LogWriter.class)) {
            ErrorHandler.handleCriticalError(plugin, "async", new RuntimeException("async"));
            ErrorHandler.handleCriticalError(plugin, "main", new RuntimeException("main"));
            var task = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler, times(1)).runTask(eq(plugin), task.capture());
            verify(manager, never()).disablePlugin(plugin);
            requireNonNull(task.getValue()).run();
            verify(manager, times(1)).disablePlugin(plugin);
            ErrorHandler.handleCriticalError(plugin, "next", new RuntimeException("next"));
            verify(manager, times(2)).disablePlugin(plugin);
        }
    }

    /**
     * 停止処理から障害処理へ再入しても、停止とscheduler予約が重複しないことの確認
     */
    @Test
    void testMainThreadDisableInProgressBlocksAsyncReservation() {
        Plugin plugin = mock(Plugin.class);
        Server server = mock(Server.class);
        PluginManager manager = mock(PluginManager.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        when(plugin.getServer()).thenReturn(server);
        when(server.getPluginManager()).thenReturn(manager);
        when(server.getScheduler()).thenReturn(scheduler);
        when(server.isPrimaryThread()).thenReturn(true);
        doAnswer(_ -> {
            ErrorHandler.handleCriticalError(plugin, "nested", new RuntimeException("nested"));
            return null;
        }).when(manager).disablePlugin(plugin);
        try (var _ = mockStatic(LogWriter.class)) {
            ErrorHandler.handleCriticalError(plugin, "main", new RuntimeException("main"));
            verify(manager, times(1)).disablePlugin(plugin);
            verify(scheduler, never()).runTask(any(), any(Runnable.class));
        }
    }

}
