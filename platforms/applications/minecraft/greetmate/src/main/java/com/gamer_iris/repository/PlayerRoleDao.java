/*
######################################################################################################################################################
# ファイル   : PlayerRoleDao.java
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
import com.gamer_iris.logging.LogWriter;
import com.gamer_iris.model.PlayerData;
import com.gamer_iris.model.RoleData;
import java.sql.*;
import java.util.*;
import java.util.Date;

/**
 * プレイヤーとロールのDB操作を担当するDAOクラス
 */
public class PlayerRoleDao {

    private static final String PLAYER_TABLE = "players";
    private static final String ROLE_TABLE = "roles";

    /**
     * UUID指定でプレイヤー情報を取得
     * 
     * @param uuid ユーザーUUID
     * @return PlayerData 実体
     */
    public static PlayerData findPlayerByUUID(UUID uuid) {
        try {
            return findPlayerByUUIDOrThrow(uuid);
        } catch (DataAccessException e) {
            return null;
        }
    }

    /**
     * UUID指定でプレイヤー情報を取得しDB障害を呼び出し元へ通知
     *
     * @param uuid ユーザーUUID
     * @return プレイヤー情報 存在しない場合はnull
     * @throws DataAccessException DB処理に失敗した場合
     */
    public static PlayerData findPlayerByUUIDOrThrow(UUID uuid) {
        try {
            return queryPlayer(uuid);
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            throw new DataAccessException("プレイヤー情報の取得に失敗しました。", e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] プレイヤー情報の取得に失敗しました。", e);
            throw new DataAccessException("プレイヤー情報の取得に失敗しました。", e);
        }
    }

    /**
     * DB接続を確立してUUID指定のプレイヤー情報を検索
     *
     * @param uuid ユーザーUUID
     * @return プレイヤー情報 存在しない場合はnull
     * @throws CriticalException DB接続情報が不正な場合
     * @throws SQLException      DB処理に失敗した場合
     */
    private static PlayerData queryPlayer(UUID uuid) throws CriticalException, SQLException {
        String sql = "SELECT id, player_name, role, uuid, update_time FROM " + PLAYER_TABLE + " WHERE uuid = ?";
        try (Connection conn = DatabaseProvider.getConnection()) {
            return queryPlayer(conn, sql, uuid);
        }
    }

    /**
     * 指定されたDB接続でプレイヤー検索を実行
     *
     * @param conn DB接続
     * @param sql  実行するSQL
     * @param uuid ユーザーUUID
     * @return プレイヤー情報 存在しない場合はnull
     * @throws SQLException DB処理に失敗した場合
     */
    private static PlayerData queryPlayer(Connection conn, String sql, UUID uuid) throws SQLException {
        try (PreparedStatement stmt = conn.prepareStatement(sql)) {
            stmt.setString(1, uuid.toString());
            return queryPlayer(stmt, uuid);
        }
    }

    /**
     * 指定されたステートメントでプレイヤー情報を取得
     *
     * @param stmt 実行するステートメント
     * @param uuid ユーザーUUID
     * @return プレイヤー情報 存在しない場合はnull
     * @throws SQLException DB処理に失敗した場合
     */
    private static PlayerData queryPlayer(PreparedStatement stmt, UUID uuid) throws SQLException {
        PlayerData result = null;
        try (ResultSet rs = stmt.executeQuery()) {
            if (rs.next()) {
                result = new PlayerData(rs.getInt("id"), rs.getString("player_name"), rs.getInt("role"), uuid,
                    rs.getTimestamp("update_time"));
            }
        }
        return result;
    }

    /**
     * プレイヤー情報を新規登録
     * 
     * @param uuid       ユーザーUUID
     * @param playerName プレイヤー名
     * @param role       ロールID
     * @return 成功した場合true
     */
    public static boolean insertPlayer(UUID uuid, String playerName, int role) {
        try {
            return insertPlayerOrThrow(uuid, playerName, role);
        } catch (DataAccessException e) {
            return false;
        }
    }

    /**
     * プレイヤー情報を新規登録しDB障害を呼び出し元へ通知
     *
     * @param uuid       ユーザーUUID
     * @param playerName プレイヤー名
     * @param role       ロールID
     * @return 登録できた場合true
     * @throws DataAccessException DB処理に失敗した場合
     */
    public static boolean insertPlayerOrThrow(UUID uuid, String playerName, int role) {
        String sql = "INSERT INTO " + PLAYER_TABLE
            + " (player_name, role, uuid, update_time) SELECT ?, ?, ?, ? WHERE NOT EXISTS "
            + "(SELECT 1 FROM ban_players WHERE ban_players.uuid = ?)";

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {

            stmt.setString(1, playerName);
            stmt.setInt(2, role);
            stmt.setString(3, uuid.toString());
            stmt.setTimestamp(4, new Timestamp(System.currentTimeMillis()));
            stmt.setString(5, uuid.toString());

            return stmt.executeUpdate() > 0;
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            throw new DataAccessException("プレイヤー登録に失敗しました。", e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] プレイヤー登録に失敗しました。", e);
            throw new DataAccessException("プレイヤー登録に失敗しました。", e);
        }
    }

    /**
     * プレイヤー名と最終活動日時を更新
     *
     * @param uuid       ユーザーUUID
     * @param playerName プレイヤー名
     * @return 更新できた場合true
     */
    public static boolean touchPlayerActivity(UUID uuid, String playerName) {
        try {
            return touchPlayerActivityOrThrow(uuid, playerName);
        } catch (DataAccessException e) {
            return false;
        }
    }

    /**
     * プレイヤー名と最終活動日時を更新しDB障害を呼び出し元へ通知
     *
     * @param uuid       ユーザーUUID
     * @param playerName プレイヤー名
     * @return 更新できた場合true
     * @throws DataAccessException DB処理に失敗した場合
     */
    public static boolean touchPlayerActivityOrThrow(UUID uuid, String playerName) {
        String sql = "UPDATE " + PLAYER_TABLE + " SET player_name = ?, update_time = ? WHERE uuid = ?";
        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {
            stmt.setString(1, playerName);
            stmt.setTimestamp(2, new Timestamp(System.currentTimeMillis()));
            stmt.setString(3, uuid.toString());
            return stmt.executeUpdate() > 0;
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            throw new DataAccessException("プレイヤーactivity更新に失敗しました。", e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] プレイヤーactivity更新に失敗しました。", e);
            throw new DataAccessException("プレイヤーactivity更新に失敗しました。", e);
        }
    }

    /**
     * UUID指定でプレイヤーを削除
     * 
     * @param uuid ユーザーUUID
     * @return 成功した場合true
     */
    public static boolean deletePlayerByUUID(UUID uuid) {
        String sql = "DELETE FROM " + PLAYER_TABLE + " WHERE uuid = ?";

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {

            stmt.setString(1, uuid.toString());
            return stmt.executeUpdate() > 0;
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] プレイヤー削除に失敗しました。", e);
        }

        return false;
    }

    /**
     * UUIDでプレイヤーのロールを更新
     * 
     * @param uuid ユーザーUUID
     * @param role ロールID
     * @return 成功した場合true
     */
    public static boolean updatePlayerRoleByUUID(UUID uuid, int role) {
        String sql = "UPDATE " + PLAYER_TABLE + " SET role = ?, update_time = ? WHERE uuid = ?";

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {

            stmt.setInt(1, role);
            stmt.setTimestamp(2, new Timestamp(System.currentTimeMillis()));
            stmt.setString(3, uuid.toString());

            return stmt.executeUpdate() > 0;
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            return false;
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] プレイヤー情報の更新に失敗しました。", e);
            return false;
        }
    }

    /**
     * roleID指定でロール情報を取得
     * 
     * @param roleId ロールID
     * @return RoleData 実体
     */
    public static RoleData findRoleByRoleId(int roleId) {
        try {
            return queryRole(roleId);
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            return null;
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] ロール情報の取得に失敗しました。", e);
            return null;
        }
    }

    /**
     * DB接続を確立してロール情報を検索
     *
     * @param roleId ロールID
     * @return ロール情報 存在しない場合はnull
     * @throws CriticalException DB接続情報が不正な場合
     * @throws SQLException      DB処理に失敗した場合
     */
    private static RoleData queryRole(int roleId) throws CriticalException, SQLException {
        String sql = "SELECT id, role, role_details, login_text, logout_text, kick_text, ban_text, update_time FROM "
            + ROLE_TABLE
            + " WHERE role = ?";

        try (Connection conn = DatabaseProvider.getConnection()) {
            return queryRole(conn, sql, roleId);
        }
    }

    /**
     * 指定されたDB接続でロール検索を実行
     *
     * @param conn   DB接続
     * @param sql    実行するSQL
     * @param roleId ロールID
     * @return ロール情報 存在しない場合はnull
     * @throws SQLException DB処理に失敗した場合
     */
    private static RoleData queryRole(Connection conn, String sql, int roleId) throws SQLException {
        try (PreparedStatement stmt = conn.prepareStatement(sql)) {
            stmt.setInt(1, roleId);
            return queryRole(stmt, roleId);
        }
    }

    /**
     * 指定されたステートメントでロール情報を取得
     *
     * @param stmt   実行するステートメント
     * @param roleId ロールID
     * @return ロール情報 存在しない場合はnull
     * @throws SQLException DB処理に失敗した場合
     */
    private static RoleData queryRole(PreparedStatement stmt, int roleId) throws SQLException {
        RoleData result = null;
        try (ResultSet rs = stmt.executeQuery()) {
            if (rs.next()) {
                int id = rs.getInt("id");
                String details = rs.getString("role_details");
                String login = rs.getString("login_text");
                String logout = rs.getString("logout_text");
                String kick = rs.getString("kick_text");
                String ban = rs.getString("ban_text");
                Date updateTime = rs.getTimestamp("update_time");

                result = new RoleData(id, roleId, details, login, logout, kick, ban, updateTime);
            }
        }
        return result;
    }

    /**
     * すべてのプレイヤー情報を取得
     * 
     * @return PlayerData 一覧
     */
    public static List<PlayerData> getAllPlayers() {
        List<PlayerData> players = new ArrayList<>();
        String sql = "SELECT id, player_name, role, uuid, update_time FROM " + PLAYER_TABLE;

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql);
            ResultSet rs = stmt.executeQuery()) {

            while (rs.next()) {
                int id = rs.getInt("id");
                String name = rs.getString("player_name");
                int role = rs.getInt("role");
                UUID uuid = UUID.fromString(rs.getString("uuid"));
                Date updateTime = rs.getTimestamp("update_time");

                players.add(new PlayerData(id, name, role, uuid, updateTime));
            }
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            return players;
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] プレイヤー一覧の取得に失敗しました。", e);
            return players;
        }

        return players;
    }

    /**
     * 指定されたロールIDがrolesテーブルに存在するか検証
     * 
     * @param roleId 検証対象のロールID
     * @return 存在すればtrue、存在しなければfalse
     */
    public static boolean isValidRole(int roleId) {
        String sql = "SELECT COUNT(*) FROM " + ROLE_TABLE + " WHERE role = ?";
        try (
            Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {
            stmt.setInt(1, roleId);
            try (ResultSet rs = stmt.executeQuery()) {
                return rs.next() && rs.getInt(1) > 0;
            }
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] ロール存在チェックに失敗しました。", e);
        }
        return false;
    }

    /**
     * 指定日数より最終更新が早いプレイヤーを削除
     * 
     * @param thresholdDays 利用終了と判断する間隔日数
     * @return 削除件数
     */
    public static int deleteInactivePlayers(int thresholdDays) {
        String sql = "DELETE FROM " + PLAYER_TABLE + " WHERE update_time < NOW() - INTERVAL ? DAY "
            + "AND NOT EXISTS (SELECT 1 FROM ban_players WHERE ban_players.uuid = players.uuid)";

        try (Connection conn = DatabaseProvider.getConnection();
            PreparedStatement stmt = conn.prepareStatement(sql)) {

            stmt.setInt(1, thresholdDays);
            return stmt.executeUpdate();
        } catch (CriticalException e) {
            ErrorHandler.handleCriticalError(Main.getInstance(), e.getMessage(), e);
            return 0;
        } catch (SQLException e) {
            LogWriter.writeError("[Greetmate] 古いプレイヤーデータの削除に失敗しました。", e);
            return 0;
        }
    }

}
