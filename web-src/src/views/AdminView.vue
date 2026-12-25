<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { useRouter } from 'vue-router';
import { miscApi } from '@/api/v7';
import { isAdmin, session, toast } from '@/stores/session';

type Role = 'admin' | 'editor' | 'viewer';

interface AdminUserRow {
  id: number;
  username: string;
  real_name?: string;
  role: Role;
  enabled: boolean;
  feishu_bound?: boolean;
  created_at?: string;
}

interface ApiKeyRow {
  id: number;
  user_id: number;
  user: string;
  real_name?: string;
  name: string;
  prefix: string;
  scopes?: string[] | null;
  expires_at?: string | null;
  last_used_at?: string | null;
  revoked?: boolean;
  active?: boolean;
}

const router = useRouter();
const tab = ref<'users' | 'keys' | 'audit'>('users');
const users = ref<AdminUserRow[]>([]);
const keys = ref<ApiKeyRow[]>([]);
const audits = ref<Array<Record<string, unknown>>>([]);
const loading = ref(false);

// Token 明文缓存（仅在管理员点击「显示」后按需解密放入内存）
const revealedTokens = reactive<Record<number, string>>({});
const newlyIssuedToken = ref<{ name: string; user: string; key: string } | null>(null);

// 用户弹窗
const showUserModal = ref(false);
const editingUser = ref<AdminUserRow | null>(null);
const savingUser = ref(false);
const userForm = reactive({
  username: '',
  real_name: '',
  role: 'editor' as Role,
  password: '',
  enabled: true,
});

// 签发 Token 弹窗
const showKeyModal = ref(false);
const creatingKey = ref(false);
const keyForm = reactive({
  user: '',
  name: '',
  scopeMode: 'inherit' as 'inherit' | 'readonly',
  expiresDays: '' as string | number,
});

async function copyText(text: string, label = 'Token') {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      throw new Error('no clipboard api');
    }
    toast(`已复制 ${label}`, 'ok');
    return;
  } catch {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      if (ok) {
        toast(`已复制 ${label}`, 'ok');
        return;
      }
    } catch {
      /* ignore */
    }
    toast('复制失败，请手动选中复制', 'warn');
  }
}

async function loadUsers() {
  const u = await miscApi.adminUsers();
  users.value = (u.items || u.users || []) as unknown as AdminUserRow[];
}

async function loadKeys() {
  const k = await miscApi.listKeys();
  keys.value = (k.items || []) as unknown as ApiKeyRow[];
}

async function loadAudits() {
  const a = await miscApi.adminAudit(100);
  audits.value = a.items || [];
}

async function loadAll() {
  loading.value = true;
  try {
    await Promise.all([loadUsers(), loadKeys(), loadAudits()]);
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载管理数据失败', 'err');
  } finally {
    loading.value = false;
  }
}

function openCreateUser() {
  editingUser.value = null;
  userForm.username = '';
  userForm.real_name = '';
  userForm.role = 'editor';
  userForm.password = '';
  userForm.enabled = true;
  showUserModal.value = true;
}

function openEditUser(u: AdminUserRow) {
  editingUser.value = u;
  userForm.username = u.username;
  userForm.real_name = u.real_name || '';
  userForm.role = u.role;
  userForm.password = '';
  userForm.enabled = u.enabled !== false;
  showUserModal.value = true;
}

async function saveUser() {
  if (savingUser.value) return;
  const username = userForm.username.trim();
  if (!username) {
    toast('用户名不能为空', 'warn');
    return;
  }
  savingUser.value = true;
  try {
    if (!editingUser.value) {
      if (!userForm.password) {
        toast('新建用户必须设置密码', 'warn');
        return;
      }
      await miscApi.adminCreateUser({
        username,
        real_name: userForm.real_name.trim(),
        role: userForm.role,
        password: userForm.password,
      });
      toast(`已新建用户 ${username}`, 'ok');
    } else {
      const payload: {
        username?: string;
        real_name?: string;
        role?: Role;
        enabled?: boolean;
        password?: string;
      } = {
        username,
        real_name: userForm.real_name.trim(),
        role: userForm.role,
        enabled: userForm.enabled,
      };
      if (userForm.password) payload.password = userForm.password;
      await miscApi.adminUpdateUser(editingUser.value.id, payload);
      toast(`已更新用户 ${username}${userForm.password ? '（密码已重置，旧会话已失效）' : ''}`, 'ok');
    }
    showUserModal.value = false;
    await loadAll();
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存用户失败', 'err');
  } finally {
    savingUser.value = false;
  }
}

async function revokeUserSessions(u: AdminUserRow) {
  if (!window.confirm(`确定踢出用户「${u.username}」的所有登录会话？`)) return;
  try {
    const res = await miscApi.adminRevokeSessions(u.id);
    toast(`已踢出 ${res.removed || 0} 个会话`, 'ok');
    await loadAudits();
  } catch (err) {
    toast(err instanceof Error ? err.message : '操作失败', 'err');
  }
}

async function deleteUser(u: AdminUserRow) {
  if (!window.confirm(`确定删除用户「${u.username}」？其关联会话与 Token 将一并清理，操作不可恢复。`)) return;
  try {
    await miscApi.adminDeleteUser(u.id);
    toast(`已删除用户 ${u.username}`, 'ok');
    await loadAll();
  } catch (err) {
    toast(err instanceof Error ? err.message : '删除失败', 'err');
  }
}

function openCreateKey() {
  keyForm.user = session.user?.username || users.value[0]?.username || '';
  keyForm.name = '';
  keyForm.scopeMode = 'inherit';
  keyForm.expiresDays = '';
  showKeyModal.value = true;
}

async function createKey() {
  if (creatingKey.value) return;
  if (!keyForm.user || !keyForm.name.trim()) {
    toast('请选择用户并填写 Token 名称', 'warn');
    return;
  }
  const daysRaw = String(keyForm.expiresDays ?? '').trim();
  let expiresDays: number | null = null;
  if (daysRaw) {
    const n = Number(daysRaw);
    if (!Number.isInteger(n) || n <= 0) {
      toast('有效天数须为正整数或留空', 'warn');
      return;
    }
    expiresDays = n;
  }
  creatingKey.value = true;
  try {
    const res = await miscApi.createKey({
      user: keyForm.user,
      name: keyForm.name.trim(),
      expires_days: expiresDays,
      scopes: keyForm.scopeMode === 'readonly' ? ['readonly'] : null,
    });
    showKeyModal.value = false;
    newlyIssuedToken.value = { name: res.name, user: res.user, key: res.key };
    revealedTokens[res.id] = res.key;
    toast(`已签发 Token：${res.name}`, 'ok');
    await Promise.all([loadKeys(), loadAudits()]);
  } catch (err) {
    toast(err instanceof Error ? err.message : '签发失败', 'err');
  } finally {
    creatingKey.value = false;
  }
}

async function toggleRevealKey(k: ApiKeyRow) {
  if (revealedTokens[k.id]) {
    delete revealedTokens[k.id];
    return;
  }
  try {
    const res = await miscApi.revealKey(k.id);
    revealedTokens[k.id] = res.key;
  } catch (err) {
    toast(err instanceof Error ? err.message : '无法解密显示该 Token', 'err');
  }
}

async function copyKey(k: ApiKeyRow) {
  let plain = revealedTokens[k.id];
  if (!plain) {
    try {
      const res = await miscApi.revealKey(k.id);
      plain = res.key;
      revealedTokens[k.id] = plain;
    } catch (err) {
      toast(err instanceof Error ? err.message : '无法读取该 Token 明文', 'err');
      return;
    }
  }
  await copyText(plain, `Token (${k.name})`);
}

async function revokeKey(k: ApiKeyRow) {
  if (!window.confirm(`确定吊销 Token「${k.name}」（前缀 ${k.prefix}）？吊销后立即失效。`)) return;
  try {
    await miscApi.revokeKey(k.id);
    delete revealedTokens[k.id];
    toast(`已吊销 Token：${k.name}`, 'ok');
    await Promise.all([loadKeys(), loadAudits()]);
  } catch (err) {
    toast(err instanceof Error ? err.message : '吊销失败', 'err');
  }
}

onMounted(async () => {
  if (!isAdmin.value) {
    toast('仅管理员可访问系统管理', 'warn');
    router.replace('/dashboard');
    return;
  }
  await loadAll();
});
</script>

<template>
  <div v-if="isAdmin" class="stack">
    <div class="card row" style="justify-content: space-between; flex-wrap: wrap; gap: 8px;">
      <div class="tabs" style="margin: 0;">
        <button class="tab-btn" :class="{ active: tab === 'users' }" type="button" @click="tab = 'users'">
          用户管理 ({{ users.length }})
        </button>
        <button class="tab-btn" :class="{ active: tab === 'keys' }" type="button" @click="tab = 'keys'">
          API Token 管理 ({{ keys.length }})
        </button>
        <button class="tab-btn" :class="{ active: tab === 'audit' }" type="button" @click="tab = 'audit'">
          审计日志 ({{ audits.length }})
        </button>
      </div>
      <div class="row" style="gap: 6px;">
        <button v-if="tab === 'users'" class="btn primary sm" type="button" @click="openCreateUser">+ 新建用户</button>
        <button v-if="tab === 'keys'" class="btn primary sm" type="button" @click="openCreateKey">+ 签发 Token</button>
        <button class="btn sm" type="button" :disabled="loading" @click="loadAll">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <!-- 用户管理 -->
    <div v-if="tab === 'users'" class="card" style="padding: 0; overflow-x: auto;">
      <table class="tbl">
        <thead>
          <tr>
            <th>ID</th>
            <th>用户名</th>
            <th>真实姓名</th>
            <th>角色</th>
            <th>状态</th>
            <th>飞书绑定</th>
            <th style="text-align: right;">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="u in users" :key="u.id">
            <td class="mono">{{ u.id }}</td>
            <td><strong>{{ u.username }}</strong><span v-if="u.id === session.user?.id" class="muted" style="font-size: 11px;"> (本人)</span></td>
            <td>{{ u.real_name || '—' }}</td>
            <td><span class="badge brand">{{ u.role }}</span></td>
            <td><span class="badge" :class="u.enabled !== false ? 'ok' : 'err'">{{ u.enabled !== false ? '启用' : '禁用' }}</span></td>
            <td><span class="badge" :class="u.feishu_bound ? 'ok' : 'muted'">{{ u.feishu_bound ? '已绑定' : '未绑定' }}</span></td>
            <td style="text-align: right; white-space: nowrap;">
              <button class="btn sm" type="button" @click="openEditUser(u)">编辑 / 改密</button>
              <button class="btn sm" type="button" style="margin-left: 4px;" @click="revokeUserSessions(u)">踢下线</button>
              <button
                class="btn sm"
                type="button"
                style="margin-left: 4px; color: var(--err);"
                :disabled="u.id === session.user?.id"
                :title="u.id === session.user?.id ? '不能删除自己' : '删除用户'"
                @click="deleteUser(u)"
              >
                删除
              </button>
            </td>
          </tr>
          <tr v-if="!users.length"><td colspan="7" class="muted" style="padding: 18px; text-align: center;">暂无用户</td></tr>
        </tbody>
      </table>
    </div>

    <!-- API Token 管理 -->
    <div v-else-if="tab === 'keys'" class="stack">
      <div
        v-if="newlyIssuedToken"
        class="card row"
        style="justify-content: space-between; gap: 10px; background: var(--ok-bg, #ecfdf5); border: 1px solid var(--ok, #10b981); flex-wrap: wrap;"
      >
        <div style="min-width: 0; flex: 1;">
          <div><strong>新签发 Token：{{ newlyIssuedToken.name }}</strong>（{{ newlyIssuedToken.user }}）</div>
          <div class="mono" style="word-break: break-all; margin-top: 4px;">{{ newlyIssuedToken.key }}</div>
        </div>
        <div class="row" style="gap: 6px;">
          <button class="btn primary sm" type="button" @click="copyText(newlyIssuedToken.key, '新 Token')">复制 Token</button>
          <button class="btn ghost sm" type="button" @click="newlyIssuedToken = null">关闭</button>
        </div>
      </div>

      <div class="card" style="padding: 0; overflow-x: auto;">
        <table class="tbl">
          <thead>
            <tr>
              <th>ID</th>
              <th>用户</th>
              <th>名称</th>
              <th>前缀</th>
              <th>状态</th>
              <th>最近使用</th>
              <th>Token 明文</th>
              <th style="text-align: right;">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="k in keys" :key="k.id">
              <td class="mono">{{ k.id }}</td>
              <td>{{ k.user }}<span v-if="k.real_name" class="muted"> ({{ k.real_name }})</span></td>
              <td>
                <strong>{{ k.name }}</strong>
                <span v-if="Array.isArray(k.scopes) && k.scopes.includes('readonly')" class="badge warn" style="margin-left: 4px;">只读</span>
              </td>
              <td class="mono muted">{{ k.prefix }}</td>
              <td>
                <span v-if="k.revoked" class="badge err">已吊销</span>
                <span v-else-if="k.active === false" class="badge warn">已过期</span>
                <span v-else class="badge ok">有效</span>
              </td>
              <td class="muted">{{ k.last_used_at ? String(k.last_used_at).slice(0, 19).replace('T', ' ') : '—' }}</td>
              <td style="min-width: 220px;">
                <span v-if="revealedTokens[k.id]" class="mono" style="font-size: 12px; word-break: break-all;">{{ revealedTokens[k.id] }}</span>
                <span v-else class="muted">••••••••</span>
              </td>
              <td style="text-align: right; white-space: nowrap;">
                <button class="btn sm" type="button" @click="toggleRevealKey(k)">
                  {{ revealedTokens[k.id] ? '隐藏' : '显示' }}
                </button>
                <button class="btn sm" type="button" style="margin-left: 4px;" @click="copyKey(k)">复制</button>
                <button
                  class="btn sm"
                  type="button"
                  style="margin-left: 4px; color: var(--err);"
                  :disabled="Boolean(k.revoked)"
                  @click="revokeKey(k)"
                >
                  吊销
                </button>
              </td>
            </tr>
            <tr v-if="!keys.length"><td colspan="8" class="muted" style="padding: 18px; text-align: center;">暂无 API Token，点击右上角「+ 签发 Token」创建</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 审计日志 -->
    <div v-else class="card" style="padding: 0; overflow-x: auto;">
      <table class="tbl">
        <thead>
          <tr><th>时间</th><th>操作人</th><th>动作</th><th>项目</th><th>目标</th></tr>
        </thead>
        <tbody>
          <tr v-for="(a, i) in audits" :key="i">
            <td class="muted">{{ String(a.ts || a.created_at || '').slice(0, 19).replace('T', ' ') }}</td>
            <td>{{ a.username || '—' }}</td>
            <td>{{ a.action }}</td>
            <td>{{ a.project || '—' }}</td>
            <td class="mono">{{ a.target || '—' }}</td>
          </tr>
          <tr v-if="!audits.length"><td colspan="5" class="muted" style="padding: 18px; text-align: center;">暂无审计记录</td></tr>
        </tbody>
      </table>
    </div>

    <!-- 新建/编辑用户弹窗 -->
    <div v-if="showUserModal" class="modal-mask" @click.self="showUserModal = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">{{ editingUser ? `编辑用户：${editingUser.username}` : '新建用户' }}</h3>
          <button class="btn ghost sm" type="button" @click="showUserModal = false">×</button>
        </div>
        <label class="field"><span>用户名 *</span><input v-model="userForm.username" placeholder="例如：zhangsan" /></label>
        <label class="field"><span>真实姓名</span><input v-model="userForm.real_name" placeholder="可选" /></label>
        <div class="form-grid">
          <label class="field">
            <span>角色 *</span>
            <select v-model="userForm.role" :disabled="Boolean(editingUser && editingUser.id === session.user?.id)">
              <option value="viewer">viewer（只读）</option>
              <option value="editor">editor（编辑）</option>
              <option value="admin">admin（管理员）</option>
            </select>
          </label>
          <label v-if="editingUser" class="field">
            <span>账号状态</span>
            <select v-model="userForm.enabled" :disabled="editingUser.id === session.user?.id">
              <option :value="true">启用</option>
              <option :value="false">禁用</option>
            </select>
          </label>
        </div>
        <label class="field">
          <span>{{ editingUser ? '新密码（留空不修改）' : '初始密码 *' }}</span>
          <input v-model="userForm.password" type="password" autocomplete="new-password" :placeholder="editingUser ? '不修改请留空' : '请输入初始密码'" />
        </label>
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showUserModal = false">取消</button>
          <button class="btn primary" type="button" :disabled="savingUser" @click="saveUser">
            {{ savingUser ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 签发 Token 弹窗 -->
    <div v-if="showKeyModal" class="modal-mask" @click.self="showKeyModal = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">签发 API Token</h3>
          <button class="btn ghost sm" type="button" @click="showKeyModal = false">×</button>
        </div>
        <label class="field">
          <span>所属用户 *</span>
          <select v-model="keyForm.user">
            <option v-for="u in users" :key="u.id" :value="u.username" :disabled="u.enabled === false">
              {{ u.username }}{{ u.real_name ? ` (${u.real_name})` : '' }} - {{ u.role }}
            </option>
          </select>
        </label>
        <label class="field"><span>Token 名称 *</span><input v-model="keyForm.name" placeholder="例如：CLI脚本 / 飞书桥接" /></label>
        <div class="form-grid">
          <label class="field">
            <span>权限范围</span>
            <select v-model="keyForm.scopeMode">
              <option value="inherit">继承用户角色</option>
              <option value="readonly">仅只读（readonly）</option>
            </select>
          </label>
          <label class="field">
            <span>有效天数（留空永不过期）</span>
            <input v-model="keyForm.expiresDays" type="number" min="1" placeholder="例如：90" />
          </label>
        </div>
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showKeyModal = false">取消</button>
          <button class="btn primary" type="button" :disabled="creatingKey" @click="createKey">
            {{ creatingKey ? '签发中…' : '签发' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
