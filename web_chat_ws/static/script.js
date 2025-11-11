
document.addEventListener('DOMContentLoaded', () => {
    const loginContainer = document.getElementById('login-container');
    const chatContainer = document.getElementById('chat-container');
    const loginForm = document.getElementById('login-form');
    const usernameInput = document.getElementById('username-input');
    const loginError = document.getElementById('login-error');
    const welcomeMessage = document.getElementById('welcome-message');
    const logoutButton = document.getElementById('logout-button');
    const chatMessages = document.getElementById('chat-messages');
    const messageInput = document.getElementById('message-input');
    const sendButton = document.getElementById('send-button');

    let username = localStorage.getItem('chat_username');
    let websocket = null;

    if (username) {
        showChat(username);
    } else {
        showLogin();
    }

    loginForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const enteredUsername = usernameInput.value.trim();
        if (!enteredUsername) return;

        try {
            const formData = new FormData();
            formData.append('username', enteredUsername);

            const response = await fetch('/login', {
                method: 'POST',
                body: formData
            });

            if (response.ok) {
                const data = await response.json();
                username = data.username;
                localStorage.setItem('chat_username', username);
                showChat(username);
            } else {
                const errorData = await response.json();
                loginError.textContent = errorData.detail || 'Login failed.';
            }
        } catch (error) {
            loginError.textContent = 'An error occurred. Please try again.';
        }
    });

    logoutButton.addEventListener('click', () => {
        localStorage.removeItem('chat_username');
        username = null;
        if (websocket) {
            websocket.close();
            websocket = null;
        }
        showLogin();
    });

    sendButton.addEventListener('click', sendMessage);
    messageInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            sendMessage();
        }
    });

    async function sendMessage() {
        const message = messageInput.value.trim();
        if (!message || !username) return;

        if (websocket && websocket.readyState === WebSocket.OPEN) {
            websocket.send(message);
            messageInput.value = '';
        } else {
            alert('WebSocket is not connected. Please wait a moment and try again.');
        }
    }

    async function fetchMessages() {
        try {
            const response = await fetch('/messages');
            if (response.ok) {
                const messages = await response.json();
                chatMessages.innerHTML = messages.join('<br>');
                chatMessages.scrollTop = chatMessages.scrollHeight;
            } else {
                console.error('Failed to fetch messages');
            }
        } catch (error) {
            console.error('An error occurred while fetching messages:', error);
        }
    }

    function connectWebSocket(user) {
        if (websocket) {
            websocket.close();
        }
        const ws_protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        websocket = new WebSocket(`${ws_protocol}//${window.location.host}/ws/${user}`);

        websocket.onopen = (event) => {
            console.log("WebSocket connected:", event);
        };

        websocket.onmessage = (event) => {
            const message = event.data;

            // Check if the message is already displayed
            const existingMessages = chatMessages.getElementsByTagName('div');
            for (let i = 0; i < existingMessages.length; i++) {
                if (existingMessages[i].textContent === message) {
                    return; // Don't append if it's a duplicate
                }
            }

            const messageElement = document.createElement('div');
            messageElement.textContent = message;
            chatMessages.appendChild(messageElement);
            chatMessages.scrollTop = chatMessages.scrollHeight;
        };

        websocket.onclose = (event) => {
            console.log("WebSocket disconnected:", event);
            setTimeout(() => connectWebSocket(user), 1000); // Attempt to reconnect
        };

        websocket.onerror = (error) => {
            console.error("WebSocket error:", error);
        };
    }



    function showChat(user) {
        loginContainer.classList.add('hidden');
        chatContainer.classList.remove('hidden');
        if (!chatContainer.classList.contains('flex')) {
            chatContainer.style.display = 'flex';
        }
        welcomeMessage.textContent = `Welcome, ${user}!`;
        fetchMessages(); // Load initial message history
        connectWebSocket(user); // Connect to WebSocket
    }

    function showLogin() {
        chatContainer.classList.add('hidden');
        chatContainer.style.display = 'none';
        loginContainer.classList.remove('hidden');
        usernameInput.value = '';
        loginError.textContent = '';
    }

    // --- Web Push Notifications ---
    const VAPID_PUBLIC_KEY = "BN0tQoXhQWHyMpn7w8P45jGlHkxZ8ajYJIauASrC5PhqHwgGfmMMUj4fuXvYtlI-nLJ-tgzezYVEd-EpMlcg598";

    function urlBase64ToUint8Array(base64String) {
        const padding = '='.repeat((4 - base64String.length % 4) % 4);
        const base64 = (base64String + padding).replace(/\-/g, '+').replace(/_/g, '/');
        const rawData = window.atob(base64);
        const outputArray = new Uint8Array(rawData.length);
        for (let i = 0; i < rawData.length; ++i) {
            outputArray[i] = rawData.charCodeAt(i);
        }
        return outputArray;
    }

    async function registerServiceWorkerAndSubscribe() {
        if ('serviceWorker' in navigator && 'PushManager' in window) {
            try {
                const registration = await navigator.serviceWorker.register('/static/service-worker.js');
                console.log('Service Worker registered');

                const notificationButton = document.getElementById('notification-toggle-button');
                if (!notificationButton) return; // Do nothing if button is not on the page

                const updateButtonState = (isSubscribed) => {
                    if (isSubscribed) {
                        notificationButton.textContent = '알림 끄기';
                        notificationButton.classList.add('subscribed');
                    } else {
                        notificationButton.textContent = '알림 켜기';
                        notificationButton.classList.remove('subscribed');
                    }
                };

                // Set initial button state
                let currentSubscription = await registration.pushManager.getSubscription();
                updateButtonState(!!currentSubscription);

                notificationButton.addEventListener('click', () => {
                    notificationButton.disabled = true; // Disable button during operation

                    registration.pushManager.getSubscription().then(subscription => {
                        if (subscription) {
                            // --- Unsubscribe ---
                            subscription.unsubscribe().then(() => {
                                fetch('/unsubscribe', {
                                    method: 'POST',
                                    body: JSON.stringify({ endpoint: subscription.endpoint }),
                                    headers: { 'Content-Type': 'application/json' }
                                });
                                updateButtonState(false);
                                notificationButton.textContent = '해지 완료!';
                                setTimeout(() => { updateButtonState(false); }, 2000);
                            }).catch(error => {
                                console.error('Failed to unsubscribe:', error);
                                alert('알림 구독 해지에 실패했습니다.');
                                updateButtonState(true); // Revert
                            }).finally(() => {
                                notificationButton.disabled = false;
                            });
                        } else {
                            // --- Subscribe (iOS compatible) ---
                            Notification.requestPermission().then(permission => {
                                if (permission !== 'granted') {
                                    throw new Error('Permission not granted for Notification');
                                }
                                return registration.pushManager.subscribe({
                                    userVisibleOnly: true,
                                    applicationServerKey: urlBase64ToUint8Array(VAPID_PUBLIC_KEY)
                                });
                            }).then(newSubscription => {
                                fetch('/subscribe', {
                                    method: 'POST',
                                    body: JSON.stringify(newSubscription),
                                    headers: { 'Content-Type': 'application/json' }
                                });
                                updateButtonState(true);
                                notificationButton.textContent = '구독 완료!';
                                setTimeout(() => { updateButtonState(true); }, 2000);
                            }).catch(error => {
                                console.error('Failed to subscribe:', error);
                                alert('알림 구독에 실패했습니다. 권한을 허용했는지 확인해주세요.');
                                updateButtonState(false); // Revert
                            }).finally(() => {
                                notificationButton.disabled = false;
                            });
                        }
                    });
                });

            } catch (error) {
                console.error('Service Worker registration failed:', error);
            }
        }
    }

                registerServiceWorkerAndSubscribe();
    
                // --- Add to Home Screen Banner for iOS ---
                const isIOS = () => /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;
                const isInStandaloneMode = () => ('standalone' in window.navigator) && (window.navigator.standalone);
    
                if (isIOS() && !isInStandaloneMode()) {
                    const banner = document.getElementById('add-to-home-screen-banner');
                    const closeButton = document.getElementById('close-banner-button');
                    banner.classList.remove('hidden');
                    closeButton.addEventListener('click', () => {
                        banner.style.display = 'none';
                    });
                }
            });
