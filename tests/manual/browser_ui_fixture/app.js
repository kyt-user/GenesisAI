// 仅使用浏览器自身的本地测试登录态，不读取或导出 Cookie。
const dialog = document.getElementById('details');
document.getElementById('open').addEventListener('click', () => dialog.showModal());
document.getElementById('close').addEventListener('click', () => dialog.close());
document.getElementById('confirm').addEventListener('click', () => {
  dialog.close(); document.getElementById('result').textContent = '安排已确认';
});
fetch('/account', {credentials:'same-origin'}).then(response => response.json()).then(account => {
  document.getElementById('account').textContent = account.signed_in
    ? `本地测试账号已登录（会话指纹 ${account.session_fingerprint.slice(0, 16)}）` : '本地测试账号未登录';
});
