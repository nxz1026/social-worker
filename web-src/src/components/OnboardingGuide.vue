<script setup lang="ts">
import { ref } from 'vue';
import { markOnboardingDone } from '@/stores/session';

const soloPoster = `${import.meta.env.BASE_URL || '/app/'}mascot/splash-solo-poster.png`;

const stepIdx = ref(0);

const steps = [
  {
    badge: '第 1 步 · 选活动',
    title: '点左边项目 → 点开一场活动',
    desc: '第一次使用可以直接点项目旁的「+」上传项目书，系统会帮你把要做的活动自动列出来。',
    tip: '找不到功能时，随时在左侧搜索框搜「简报在哪」或直接问右上角 AI 小搭档。',
  },
  {
    badge: '第 2 步 · 丢材料',
    title: '照片、发票直接拖进去就好',
    desc: '不用自己改文件名或分类，把活动照片、签到照、电子发票 PDF 直接拖进页面（或者右下角小吉祥物），它会自动帮你归好。',
    tip: '也可以随手记一句实到人数和居民反馈，出简报时会自动用上。',
  },
  {
    badge: '第 3 步 · 轻松出稿',
    title: '按「活动前 → 活动后 → 报账」三步走',
    desc: '每一步只显示当下要填的几项和要做的文件。点「用 WPS 打开」微调后直接保存，系统会自动同步回来。',
    tip: '右下角的「更多工具」里收起了通讯录、知识库和模板，需要时再展开。',
  },
];

function finish() {
  stepIdx.value = 0;
  markOnboardingDone();
}
</script>

<template>
  <div class="modal-mask" @click.self="finish">
    <div class="modal-box onboard-card">
      <div class="row" style="justify-content: space-between; align-items: flex-start;">
        <div class="row" style="gap: 12px;">
          <img :src="soloPoster" alt="社工小助手" class="onboard-avatar" />
          <div>
            <span class="badge brand">{{ steps[stepIdx].badge }}</span>
            <h3 class="card-title" style="margin: 6px 0 0; font-size: 18px;">{{ steps[stepIdx].title }}</h3>
          </div>
        </div>
        <button class="btn ghost sm" type="button" title="关闭引导" @click="finish">×</button>
      </div>

      <p style="margin: 2px 0 0; font-size: 13.5px; line-height: 1.65;">{{ steps[stepIdx].desc }}</p>
      <div class="onboard-tip">💡 {{ steps[stepIdx].tip }}</div>

      <div class="row" style="justify-content: space-between; margin-top: 4px;">
        <div class="row" style="gap: 6px;">
          <span
            v-for="(_, i) in steps"
            :key="i"
            class="onboard-dot"
            :class="{ active: i === stepIdx }"
          />
        </div>
        <div class="row" style="gap: 8px;">
          <button v-if="stepIdx > 0" class="btn sm" type="button" @click="stepIdx -= 1">上一步</button>
          <button v-if="stepIdx < steps.length - 1" class="btn primary sm" type="button" @click="stepIdx += 1">下一步</button>
          <button v-else class="btn primary sm" type="button" @click="finish">开始使用</button>
        </div>
      </div>
    </div>
  </div>
</template>
