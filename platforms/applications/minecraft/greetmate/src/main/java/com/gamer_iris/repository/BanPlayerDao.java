/*
######################################################################################################################################################
# ファイル   : BanPlayerDao.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.repository;

import com.gamer_iris.Main;
import com.gamer_iris.database.DatabaseProvider;
import com.gamer_iris.exception.CriticalException;
import com.gamer_iris.exception.ErrorHandler;
import com.gamer_iris.model.BanPlayerData;
import com.gamer_iris.logging.LogWriter;
import java.sql.*;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.UUID;

/**
 * BAN登録プレイヤーのDB操作を担当するDAOクラス
 */
public class BanPlayerDao {

    private static final String TABLE_NAME = "ban_players";

    /**
     * すべてのBANプレイヤー情報を取得
     * 
     * @return BANデータリスト
     */
    public static List<BanPlayerData> getAll() {
        try {
            return getAllOrThrow();
        } catch (DataAccessException e) {
            return List.of();
        }
    }

    /**
     * すべてのBANプレイヤー情報を取得しDB障害を呼び出し元へ通知
     *
     * @return BANデータリスト
     * @throws DataAccessException DB処理に失敗した場合
     */
    public static List<BanPlayerData> getAllOrThrow() {
        List<BanPlayerData> result = new ArrayList<>();

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(
                "SELECT id, player_name, role, uuid, reason, update_time FROM " + TABLE_NAME);
            ResultSet rs = stmt.executeQuery()) {

            while (rs.next()) {
                int id = rs.getInt("id");
                String name = rs.getString("player_name");
                int role = rs.getInt("role");
                UUID uuid = UUID.fromString(rs.getString("uuid"));
                String reason = rs.getString("reason");
                Date updateTime = rs.getTimestamp("update_time");

                result.add(new BanPlayerData(id, name, role, uuid, reason, updateTime));
            }
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            throw new DataAccessException("BAN情報の取得に失敗しました。", e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] BAN情報の取得に失敗しました。", e);
            throw new DataAccessException("BAN情報の取得に失敗しました。", e);
        }

        return result;
    }

    /**
     * BANプレイヤー情報をDBへ登録
     * 
     * @param ban 登録対象のBANデータ
     * @return 登録できた場合true
     */
    public static boolean insert(BanPlayerData ban) {
        String sql = "INSERT INTO " + TABLE_NAME
            + " (player_name, role, uuid, reason, update_time) VALUES (?, ?, ?, ?, ?)";

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {

            stmt.setString(1, ban.getPlayerName());
            stmt.setInt(2, ban.getRole());
            stmt.setString(3, ban.getUuid().toString());
            stmt.setString(4, ban.getReason());
            stmt.setTimestamp(5, new Timestamp(ban.getUpdateTime().getTime()));
            boolean inserted = stmt.executeUpdate() > 0;

            if (inserted) {
                LogWriter.writeInfo("[Greetmate] BANプレイヤーを登録: " + ban.getPlayerName());
            }
            return inserted;
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            return false;
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] BANプレイヤーの登録に失敗しました。", e);
            return false;
        }
    }

    /**
     * UUID指定でBANプレイヤーをDBから削除
     * 
     * @param uuid BANプレイヤーUUID
     * @return 削除された場合true
     */
    public static boolean delete(UUID uuid) {
        try {
            return deleteOrThrow(uuid);
        } catch (DataAccessException e) {
            return false;
        }
    }

    /**
     * UUID指定でBANプレイヤーを削除しDB障害を呼び出し元へ通知
     *
     * @param uuid BANプレイヤーUUID
     * @return 削除できた場合true
     * @throws DataAccessException DB処理に失敗した場合
     */
    public static boolean deleteOrThrow(UUID uuid) {
        String sql = "DELETE FROM " + TABLE_NAME + " WHERE uuid = ?";

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {

            stmt.setString(1, uuid.toString());
            int affected = stmt.executeUpdate();
            return affected > 0;
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            throw new DataAccessException("BANプレイヤーの削除に失敗しました。", e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] BANプレイヤーの削除に失敗しました。", e);
            throw new DataAccessException("BANプレイヤーの削除に失敗しました。", e);
        }
    }

    /**
     * UUID指定のBANプレイヤーが存在するか確認
     *
     * @param uuid BANプレイヤーUUID
     * @return 存在する場合true
     */
    public static boolean exists(UUID uuid) {
        try {
            return existsOrThrow(uuid);
        } catch (DataAccessException e) {
            return false;
        }
    }

    /**
     * UUID指定のBANプレイヤーが存在するか確認しDB障害を呼び出し元へ通知
     *
     * @param uuid BANプレイヤーUUID
     * @return 存在する場合true
     * @throws DataAccessException DB処理に失敗した場合
     */
    public static boolean existsOrThrow(UUID uuid) {
        String sql = "SELECT COUNT(*) FROM " + TABLE_NAME + " WHERE uuid = ?";
        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {
            stmt.setString(1, uuid.toString());
            try (ResultSet rs = stmt.executeQuery()) {
                return rs.next() && rs.getInt(1) > 0;
            }
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            throw new DataAccessException("BAN存在確認に失敗しました。", e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] BAN存在確認に失敗しました。", e);
            throw new DataAccessException("BAN存在確認に失敗しました。", e);
        }
    }

}
