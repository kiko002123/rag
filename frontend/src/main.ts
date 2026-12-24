import {createApp} from 'vue'
import {createPinia} from 'pinia'
import {createRouter,createWebHashHistory} from 'vue-router'
import App from './Gate.vue'
import './style.css'
const bootstrap=location.hash.match(/^#\/(setup|invite)\/([A-Za-z0-9_-]{40,60})$/)
if(bootstrap)history.replaceState(null,'','/')
const router=createRouter({history:createWebHashHistory(),routes:[{path:'/:pathMatch(.*)*',component:App}]})
createApp(App,{bootstrap}).use(createPinia()).use(router).mount('#app')
