import {request, ApiError} from './api.js';

const form = document.getElementById('login');
const message = document.getElementById('message');
const button = form.querySelector('button');
const password = document.getElementById('password');
let blockedUntil = 0;

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (Date.now() < blockedUntil) return;
  button.disabled = true;
  message.textContent = '';
  try {
    await request('/auth/login', {method: 'POST', redirect: false, body: {
      username: document.getElementById('username').value, password: password.value
    }});
    window.location.replace('/');
  } catch (error) {
    if (error instanceof ApiError && error.status === 429) {
      const seconds = Math.max(1, Number(error.retryAfter) || 60);
      blockedUntil = Date.now() + seconds * 1000;
      message.textContent = 'Too many attempts. Try again in ' + seconds + ' seconds.';
      setTimeout(() => { button.disabled = false; }, seconds * 1000);
    } else {
      message.textContent = error instanceof ApiError ? 'Sign-in failed.' : 'Could not connect. Try again.';
    }
  } finally {
    password.value = '';
    if (Date.now() >= blockedUntil) button.disabled = false;
  }
});
