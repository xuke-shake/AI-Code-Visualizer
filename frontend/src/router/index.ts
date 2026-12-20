import { createRouter, createWebHistory } from 'vue-router'
import { pinia } from '@/stores'
import { useUserStore } from '@/stores/userStore'
import LoginView from '@/views/LoginView.vue'
import ProjectListView from '@/views/ProjectListView.vue'
import WorkspaceView from '@/views/WorkspaceView.vue'
import AdminDashboard from '@/views/AdminDashboard.vue'
import TaskCenterView from '@/views/TaskCenterView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/projects' },
    { path: '/login', component: LoginView, meta: { public: true } },
    { path: '/projects', component: ProjectListView, meta: { requiresAuth: true } },
    { path: '/tasks', component: TaskCenterView, meta: { requiresAuth: true } },
    { path: '/scenarios', component: () => import('@/views/ScenarioStartView.vue'), meta: { requiresAuth: true } },
    { path: '/workspace/:projectId/scenarios', component: () => import('@/views/ScenarioView.vue'), meta: { requiresAuth: true } },
    { path: '/workspace/:projectId', component: WorkspaceView, meta: { requiresAuth: true } },
    { path: '/admin', component: AdminDashboard, meta: { requiresAuth: true, role: 'admin' } },
  ],
})

router.beforeEach(async (to) => {
  const userStore = useUserStore(pinia)
  const authenticated = await userStore.hydrate()

  if (to.meta.public) {
    if (authenticated && to.path === '/login') {
      return userStore.isAdmin ? '/admin' : '/projects'
    }
    return true
  }

  if (!authenticated) {
    return '/login'
  }

  if (to.meta.role === 'admin' && !userStore.isAdmin) {
    return '/projects'
  }

  return true
})

export default router
