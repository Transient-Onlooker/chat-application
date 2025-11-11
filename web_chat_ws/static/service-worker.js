self.addEventListener('push', event => {
    const data = event.data.json();
    const title = data.title || 'New Message';
    const options = {
        body: data.body,
        icon: 'icon.jpg', // You can add an icon file
        badge: 'badge.jpg' // And a badge
    };

    event.waitUntil(
        self.registration.showNotification(title, options)
    );
});
