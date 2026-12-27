'use strict';

const input = document.getElementById('pin');
const submit = document.getElementById('pin-submit');
const message = document.getElementById('pin-message');
if (matchMedia('(pointer: fine)').matches) input.focus({preventScroll: true});
input.addEventListener('input', () => { message.textContent = ''; });

document.getElementById('pin-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (submit.disabled) return;
  submit.disabled = true;
  message.textContent = '';
  try {
    const response = await fetch('/f/api/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({pin: input.value}),
      cache: 'no-store'
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data?.ok) {
      message.textContent = data?.error || '로그인하지 못했습니다. 다시 시도해 주세요.';
    } else {
      input.value = '';
      location.replace('/f/send');
      return;
    }
  } catch {
    message.textContent = '서버에 연결할 수 없습니다.';
  }
  submit.disabled = false;
  input.focus();
  input.select();
});
