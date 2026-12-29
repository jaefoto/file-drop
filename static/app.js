'use strict';

const byId = (id) => document.getElementById(id);
const extensions = ['pptx', 'ppt', 'pdf', 'doc', 'docx', 'hwp', 'hwpx', 'xls', 'xlsx', 'png', 'jpg', 'jpeg', 'mp4', 'txt', 'zip', 'key', 'ppsx', 'mov', 'mp3', 'csv', 'webp'];
const maxBytes = 2 * 1024 ** 3;
const maxFiles = 15;
const retentionDays = byId('retention-days');
const defaultDays = 3;
for (let day = 1; day <= 30; day++) {
  retentionDays.add(new Option(day + '일', String(day), day === defaultDays, day === defaultDays));
}
let picked = [];
let uploading = false;
// One id per selection, kept across resends so a lost response cannot publish it twice.
let uploadId = null;
retentionDays.addEventListener('change', () => { uploadId = null; });
let receiveEntry = new URL('/f', location.origin);

function show(view) {
  for (const key of ['receive', 'send', 'sent', 'share']) byId(key).hidden = key !== view;
  const isSender = view === 'send' || view === 'sent';
  byId('nav-send').toggleAttribute('aria-current', isSender);
  byId('nav-receive').toggleAttribute('aria-current', !isSender);
  byId(isSender ? 'nav-send' : 'nav-receive').setAttribute('aria-current', 'page');
  document.title = byId(view + '-title').textContent + ' · 파일 전달';
}

function notify(id, text = '', error = false) {
  const el = byId(id);
  el.textContent = text;
  el.classList.toggle('error', error);
}

function sizeText(n) {
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toLocaleString('ko-KR', {maximumFractionDigits: 1}) + ' KiB';
  if (n < 1024 ** 3) return (n / (1024 ** 2)).toLocaleString('ko-KR', {maximumFractionDigits: 1}) + ' MiB';
  return (n / (1024 ** 3)).toLocaleString('ko-KR', {maximumFractionDigits: 2}) + ' GiB';
}

function expiryText(timestamp) {
  return new Intl.DateTimeFormat('ko-KR', {
    timeZone: 'Asia/Seoul', month: 'long', day: 'numeric', hour: 'numeric', minute: '2-digit'
  }).format(new Date(timestamp * 1000)) + ' 만료';
}

function httpURL(url, base = location.origin) {
  if (typeof url !== 'string' || !url) throw new Error('주소를 확인할 수 없습니다.');
  const parsed = new URL(url, base);
  if (!['https:', 'http:'].includes(parsed.protocol)) throw new Error('주소를 확인할 수 없습니다.');
  return parsed;
}

function localFileURL(path, base = location.origin) {
  const url = httpURL(path, base);
  if (url.origin !== base || !url.pathname.startsWith('/f/')) throw new Error('파일 주소를 확인할 수 없습니다.');
  return url.href;
}

async function api(path, options) {
  let response;
  try { response = await fetch(path, {...options, cache: 'no-store'}); }
  catch { throw new Error('서버에 연결할 수 없습니다.'); }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const error = new Error(data?.error || '다시 시도해 주세요.');
    error.status = response.status;
    throw error;
  }
  return data;
}

const deleteDialog = byId('delete-confirm');
let deletePath;

function deleteButton(label, description, question, path) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'delete-button';
  button.textContent = label;
  button.setAttribute('aria-label', description);
  button.addEventListener('click', () => {
    deletePath = path;
    notify('recent-message');
    notify('delete-message');
    byId('delete-question').textContent = question;
    deleteDialog.showModal();
    byId('cancel-delete').focus();
  });
  return button;
}

byId('cancel-delete').addEventListener('click', () => deleteDialog.close());
deleteDialog.addEventListener('cancel', event => {
  if (byId('confirm-delete').disabled) event.preventDefault();
});
byId('confirm-delete').addEventListener('click', async () => {
  const confirm = byId('confirm-delete');
  const cancel = byId('cancel-delete');
  confirm.disabled = cancel.disabled = true;
  confirm.textContent = '삭제 중…';
  try {
    await api(deletePath, {method: 'DELETE'});
    deleteDialog.close();
    await checkOwner();
    notify('recent-message', '삭제했습니다.');
    if (!byId('send').hidden) {
      if (!byId('recent').hidden) byId('recent').querySelector('summary').focus();
      else if (!byId('upload-form').hidden) byId('picker').focus();
      else byId('recheck').focus();
    }
  } catch (error) {
    notify('delete-message', error.message, true);
    if (error.status === 401 || error.status === 403) {
      deleteDialog.close();
      await checkOwner();
    }
  } finally {
    confirm.disabled = cancel.disabled = false;
    confirm.textContent = '삭제';
  }
});

function showRecent(bundles = []) {
  const list = byId('recent-list');
  list.replaceChildren();
  for (const bundle of bundles) {
    const row = document.createElement('li');
    row.className = 'recent-bundle';
    const header = document.createElement('div');
    header.className = 'recent-header';
    const link = document.createElement('a');
    link.href = localFileURL(bundle.url, receiveEntry.origin);
    link.textContent = '수령 코드 ' + formatCode(bundle.code);
    const path = '/f/api/owner/shares/' + encodeURIComponent(bundle.token);
    header.append(link);
    if (bundle.files.length > 1) {
      header.append(deleteButton('전체 삭제', link.textContent + ' 전체 삭제',
        link.textContent + '의 파일 ' + bundle.files.length + '개를 모두 삭제할까요?', path));
    }
    const expiry = document.createElement('span');
    expiry.className = 'file-size';
    expiry.textContent = expiryText(bundle.expires_at);
    const files = document.createElement('ul');
    files.className = 'recent-files';
    for (const file of bundle.files) {
      const item = document.createElement('li');
      const name = document.createElement('bdi');
      name.textContent = file.name;
      item.append(name, deleteButton('삭제', file.name + ' 삭제',
        '‘' + file.name + '’ 파일을 삭제할까요?', path + '/files/' + file.position));
      files.append(item);
    }
    row.append(header, expiry, files);
    list.append(row);
  }
  byId('recent').hidden = list.childElementCount === 0;
}

function formatCode(code) {
  return String(code).replace(/^(\d{4})(\d{4})$/, '$1 $2');
}

async function checkOwner() {
  showRecent();
  byId('owner-panel').hidden = false;
  byId('recheck').hidden = true;
  byId('upload-form').hidden = true;
  notify('owner-message', '로그인 확인 중…');
  try {
    const settings = await api('/f/api/owner?recent=all');
    if (!settings.authorized) {
      location.replace('/f/send');
      return;
    }
    const receiveOrigin = settings.receive_base ? httpURL(settings.receive_base).origin : location.origin;
    receiveEntry = httpURL(settings.receive_entry || '/f', receiveOrigin);
    if (receiveEntry.origin !== receiveOrigin) throw new Error('받는 주소를 확인할 수 없습니다.');
    byId('nav-receive').href = receiveEntry.href;
    showRecent(settings.recent);
    byId('owner-panel').hidden = true;
    byId('upload-form').hidden = false;
    byId('logout').hidden = false;
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      location.replace('/f/send');
      return;
    }
    notify('owner-message', error.message, true);
    byId('recheck').hidden = false;
  }
}

byId('recheck').addEventListener('click', checkOwner);
byId('logout').addEventListener('click', async () => {
  const button = byId('logout');
  button.disabled = true;
  try {
    await api('/f/api/logout', {method: 'POST'});
    location.replace('/f/send');
  } catch (error) {
    const status = !byId('sent').hidden ? 'copy-message' : byId('upload-form').hidden ? 'owner-message' : 'upload-message';
    notify(status, error.message, true);
    button.disabled = false;
  }
});

const digits = (s) => s.normalize('NFKC').replace(/[\s-]/g, '');
byId('lookup-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = byId('code');
  const code = digits(input.value);
  if (!/^\d{4}(?:\d{4})?$/.test(code)) {
    notify('lookup-message', '수령 코드를 확인해 주세요.', true);
    input.focus();
    return;
  }
  const button = event.currentTarget.querySelector('button');
  button.disabled = true;
  notify('lookup-message', '찾는 중…');
  try {
    const result = await api('/f/api/lookup', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code})});
    location.assign(localFileURL(result.url));
  } catch (error) {
    notify('lookup-message', error.message, true);
    button.disabled = false;
    input.focus();
  }
});
byId('code').addEventListener('input', () => notify('lookup-message'));

function fileRow(file, action) {
  const row = document.createElement('li');
  const info = document.createElement('div');
  info.className = 'file-info';
  const name = document.createElement('bdi');
  name.className = 'file-name';
  name.textContent = file.name;
  const size = document.createElement('span');
  size.className = 'file-size';
  size.textContent = sizeText(file.size);
  info.append(name, size);
  action.className = 'button secondary';
  row.append(info, action);
  return row;
}

function listPicked() {
  const list = byId('selected');
  list.replaceChildren();
  for (const file of picked) {
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = '빼기';
    remove.disabled = uploading;
    remove.setAttribute('aria-label', file.name + ' 빼기');
    remove.addEventListener('click', () => { picked = picked.filter(f => f !== file); uploadId = null; listPicked(); });
    list.append(fileRow(file, remove));
  }
  byId('picker').disabled = uploading;
  byId('logout').disabled = uploading;
  retentionDays.disabled = uploading;
  byId('upload').disabled = uploading || picked.length === 0;
  byId('upload').textContent = uploading ? '올리는 중…' : picked.length ? '파일 ' + picked.length + '개 올리기' : '파일 올리기';
}

function addFiles(files) {
  if (uploading) return;
  const next = [...picked];
  let error = '';
  for (const f of files) {
    if (!extensions.includes(f.name.split('.').pop().toLowerCase())) {
      error = f.name + '은 지원하지 않는 파일 형식입니다.';
      break;
    }
    if (!next.some(old => old.name === f.name && old.size === f.size && old.lastModified === f.lastModified)) next.push(f);
  }
  if (!error && next.length > maxFiles) error = '파일은 한 번에 15개까지 올릴 수 있습니다.';
  if (!error && next.reduce((sum, f) => sum + f.size, 0) > maxBytes) error = '한 번에 2 GiB까지 올릴 수 있습니다.';
  if (!error && next.length !== picked.length) {
    picked = next;
    uploadId = null;
  }
  notify('upload-message', error, Boolean(error));
  listPicked();
}
const picker = byId('picker');
picker.accept = extensions.map(e => '.' + e).join(',');
picker.addEventListener('change', () => { addFiles(picker.files); picker.value = ''; });
const zone = byId('drop-zone');
zone.addEventListener('dragover', (event) => { event.preventDefault(); if (!uploading) zone.classList.add('dragging'); });
zone.addEventListener('dragleave', () => zone.classList.remove('dragging'));
zone.addEventListener('drop', (event) => {
  event.preventDefault();
  zone.classList.remove('dragging');
  addFiles(event.dataTransfer.files);
});

function uploadFiles() {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', '/f/api/upload');
    request.responseType = 'json';
    if (uploadId) request.setRequestHeader('X-Upload-Id', uploadId);
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) byId('upload-progress').value = Math.round(event.loaded / event.total * 100);
    };
    request.onerror = () => reject(new Error('업로드에 실패했습니다. 다시 시도해 주세요.'));
    request.onload = () => {
      const data = request.response;
      if (request.status >= 200 && request.status < 300 && data) resolve(data);
      else {
        const error = new Error(data?.error || '파일을 올리지 못했습니다. 다시 시도하세요.');
        error.status = request.status;
        reject(error);
      }
    };
    const data = new FormData();
    data.append('retention_days', retentionDays.value);
    for (const file of picked) data.append('files', file);
    request.send(data);
  });
}

byId('upload-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!picked.length || uploading) return;
  uploading = true;
  uploadId ??= globalThis.crypto?.randomUUID?.() ?? null;
  listPicked();
  byId('upload-progress').value = 0;
  byId('upload-progress').hidden = false;
  notify('upload-message');
  try {
    const result = await uploadFiles();
    byId('receive-address').href = receiveEntry.href;
    byId('receive-address').textContent = receiveEntry.host + (receiveEntry.pathname === '/' ? '' : receiveEntry.pathname);
    byId('result-code').textContent = formatCode(result.code);
    byId('direct-url').value = localFileURL(result.url, receiveEntry.origin);
    byId('sent-expiry').textContent = expiryText(result.expires_at);
    picked = [];
    uploadId = null;
    retentionDays.value = String(defaultDays);
    notify('copy-message');
    show('sent');
    byId('sent-title').focus();
  } catch (error) {
    notify('upload-message', error.message, true);
    if (error.status === 401 || error.status === 403) await checkOwner();
  } finally {
    uploading = false;
    listPicked();
    byId('upload-progress').hidden = true;
  }
});

async function copy(value, success) {
  try {
    await navigator.clipboard.writeText(value);
    notify('copy-message', success);
  } catch {
    notify('copy-message', '직접 선택해 복사해 주세요.', true);
  }
}
byId('copy-code').addEventListener('click', () => copy(digits(byId('result-code').textContent), '수령 코드를 복사했습니다.'));
byId('copy-link').addEventListener('click', () => copy(byId('direct-url').value, '받는 링크를 복사했습니다.'));
byId('direct-url').addEventListener('focus', (event) => event.target.select());
byId('another').addEventListener('click', () => { show('send'); notify('upload-message'); checkOwner(); });

async function loadShare(token) {
  const list = byId('downloads');
  list.replaceChildren();
  byId('share-actions').hidden = true;
  byId('share-expiry').textContent = '';
  notify('share-summary', '불러오는 중…');
  try {
    const result = await api('/f/api/share/' + encodeURIComponent(token));
    for (const file of result.files) {
      const link = document.createElement('a');
      link.href = localFileURL(file.url);
      link.download = file.name;
      link.textContent = '받기';
      link.setAttribute('aria-label', file.name + ' 받기');
      list.append(fileRow(file, link));
    }
    notify('share-summary');
    byId('share-expiry').textContent = expiryText(result.expires_at);
  } catch (error) {
    list.replaceChildren();
    notify('share-summary', error.message, true);
    byId('share-actions').hidden = false;
  }
}

const path = location.pathname.replace(/\/$/, '');
if (path === '/f/send') {
  show('send');
  checkOwner();
  addEventListener('pageshow', (event) => { if (event.persisted) location.reload(); });
} else if (path.startsWith('/f/s/')) {
  const token = path.slice('/f/s/'.length);
  show('share');
  byId('share-retry').addEventListener('click', () => loadShare(token));
  loadShare(token);
} else {
  show('receive');
  if (matchMedia('(pointer: fine)').matches) byId('code').focus({preventScroll: true});
}
