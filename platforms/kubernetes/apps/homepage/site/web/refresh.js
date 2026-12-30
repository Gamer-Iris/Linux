/*
######################################################################################################################################################
# ファイル   : refresh.js
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
(function (scope) {
  // 入力・非表示・通信断の間は画面を残し、復帰後に一度だけ更新する。
  function createRefresh({minutes, now, visible, online, editing, probe, reload}) {
    let due = now() + minutes * 60000;
    let pending = false;
    let done = false;
    return async function tick() {
      if (!minutes || pending || done || now() < due || !visible() || !online() || editing()) return false;
      pending = true;
      try {
        if (!await probe() || !visible() || !online() || editing()) return false;
        done = true;
        reload();
        return true;
      } catch {return false;}
      finally {pending = false;}
    };
  }
  if (typeof module !== 'undefined') module.exports = {createRefresh};
  else scope.homepageRefresh = createRefresh;
})(typeof window === 'undefined' ? globalThis : window);
