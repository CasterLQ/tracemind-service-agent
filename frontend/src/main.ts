import { createApp } from 'vue';
import App from './App.vue';
import './style.css';
import './knowledge.css';
import './workspace.css';
import './business.css';
import { router } from './router';

createApp(App).use(router).mount('#app');
