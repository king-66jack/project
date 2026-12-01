(() => {
  const byId = (id) => document.getElementById(id);
  const elements = {
    stepsNav: byId('wizard-steps'),
    devNote: byId('dev-note'),
    form: byId('data-form'),
    directory: byId('data-directory'),
    choose: byId('choose-directory'),
    useDefault: byId('use-default'),
    useLegacy: byId('use-legacy'),
    dataPath: byId('data-path'),
    modelsPath: byId('models-path'),
    runtimePath: byId('runtime-path'),
    runtimeHelp: byId('runtime-help'),
    runtimeSourceNote: byId('runtime-source-note'),
    runtimeUsage: byId('runtime-usage'),
    legacyNote: byId('legacy-data-note'),
    legacyPaths: byId('legacy-data-paths'),
    switchWarning: byId('switch-warning'),
    switchExplanation: byId('switch-explanation'),
    acknowledge: byId('acknowledge-switch'),
    start: byId('start-service'),
    devBypass: byId('dev-bypass'),
    checkSummary: byId('check-summary-text'),
    checkTime: byId('check-summary-time'),
    checkError: byId('check-error'),
    checkErrorMessage: byId('check-error-message'),
    checkErrorRecovery: byId('check-error-recovery'),
    runtimeHint: byId('runtime-hint'),
    runtimeHintText: byId('runtime-hint-text'),
    checkList: byId('check-list'),
    checksBack: byId('checks-back'),
    recheck: byId('recheck'),
    checksNext: byId('checks-next'),
    checksBlocker: byId('checks-blocker'),
    planError: byId('plan-error'),
    planErrorMessage: byId('plan-error-message'),
    planErrorRecovery: byId('plan-error-recovery'),
    planLoading: byId('plan-loading'),
    planContent: byId('plan-content'),
    planTotal: byId('plan-total'),
    planSources: byId('plan-sources'),
    planDisk: byId('plan-disk'),
    planSteps: byId('plan-steps'),
    consent: byId('install-consent'),
    planReload: byId('plan-reload'),
    installStart: byId('install-start'),
    installRun: byId('install-run'),
    installNotice: byId('install-notice'),
    installPhase: byId('install-phase'),
    installPercent: byId('install-percent'),
    installOverall: byId('install-overall'),
    installMessage: byId('install-message'),
    installFill: byId('install-fill'),
    installSteps: byId('install-steps'),
    installLog: byId('install-log'),
    installError: byId('install-error'),
    installErrorTitle: byId('install-error-title'),
    installErrorMessage: byId('install-error-message'),
    installErrorRecovery: byId('install-error-recovery'),
    installCancel: byId('install-cancel'),
    installRetry: byId('install-retry'),
    completeData: byId('complete-data'),
    completeModels: byId('complete-models'),
    completeMarker: byId('complete-marker'),
    completeIssue: byId('complete-issue'),
    completeIssueMessage: byId('complete-issue-message'),
    completeIssueRecovery: byId('complete-issue-recovery'),
    completeRerun: byId('complete-rerun'),
    enterWorkbench: byId('enter-workbench'),
    globalIssue: byId('global-issue'),
    globalIssueTitle: byId('global-issue-title'),
    globalIssueMessage: byId('global-issue-message'),
    globalIssueRecovery: byId('global-issue-recovery'),
    openData: byId('open-data'),
    quit: byId('quit-app'),
  };

  const LINE_BREAK = String.fromCharCode(10);
  const STEP_INDEX = { data: 1, checks: 2, install: 3, complete: 4 };
  /** ③ 每步写入目标的文案：安装态两个根并列在安装目录，数据目录只留 jobs/voices。 */
  const WRITE_TARGET_LABELS = {
    runtime_root: '安装目录 runtime',
    models_root: '安装目录 models',
    data_directory: '数据目录',
  };
  const PANELS = {
    data: document.querySelector('[data-panel="data"]'),
    checks: document.querySelector('[data-panel="checks"]'),
    install: document.querySelector('[data-panel="install"]'),
    complete: document.querySelector('[data-panel="complete"]'),
  };

  let state = null;
  let shellStep = null;
  let stepOverride = null;
  let viewStep = 'data';
  let busy = false;
  let directoryDirty = false;
  let transientIssue = null;
  let checkRequested = false;
  let planRequested = false;
  /** ② 只读一次安装计划：只为“运行时未安装”告知条，失败不重试、不打扰。 */
  let planHintRequested = false;

  function samePath(left, right) {
    if (!left || !right) return false;
    const normalize = (value) => {
      const parts = String(value).replace(/\\/g, '/').split('/');
      const output = [];
      for (const part of parts) {
        if (!part || part === '.') continue;
        if (part === '..') output.pop();
        else output.push(part);
      }
      return `/${output.join('/')}`.toLowerCase();
    };
    return normalize(left) === normalize(right);
  }

  function formatBytes(value) {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '未知';
    if (value >= 1e9) return `${(value / 1e9).toFixed(1)} GB`;
    return `${Math.round(value / 1e6)} MB`;
  }

  function shortTime(iso) {
    if (!iso || typeof iso !== 'string') return '';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleString('zh-CN', { hour12: false });
  }

  // Electron prefixes every rejected invoke with the channel name; keep the user copy clean.
  const ipcPrefix = /^Error invoking remote method '[^']*': (?:\w*Error: )?/;

  function errorMessage(error) {
    const raw = error instanceof Error
      ? error.message
      : error && typeof error.message === 'string'
        ? error.message
        : '';
    return String(raw ?? '').replace(ipcPrefix, '').trim() || '操作未完成，请重试。';
  }

  function fillIssue(box, messageNode, recoveryNode, message, recovery) {
    box.hidden = !message && !recovery;
    if (box.hidden) return;
    if (messageNode) messageNode.textContent = message || '';
    if (recoveryNode) recoveryNode.textContent = recovery || '';
  }

  /* ------------------------------------------------------------ 步骤索引 */

  function renderSteps(wizard) {
    const current = STEP_INDEX[viewStep] || wizard.index;
    const report = wizard.checks.report;
    const checksFailed = !!report && !report.ok;
    const installFailed = wizard.install.state === 'failed';
    for (const item of elements.stepsNav.querySelectorAll('li')) {
      const step = item.dataset.step;
      const index = STEP_INDEX[step] || 1;
      let stepState = index < current ? 'done' : index === current ? 'active' : 'pending';
      if (step === 'checks' && checksFailed) stepState = 'error';
      if (step === 'install' && installFailed) stepState = 'error';
      item.dataset.state = stepState;
      item.setAttribute('aria-current', step === viewStep ? 'step' : 'false');
    }
    elements.devNote.hidden = !wizard.devBypass;
  }

  /* -------------------------------------------------------------- ① 数据 */

  function renderData(wizard) {
    const active = busy || state.phase === 'starting' || state.phase === 'ready';
    const protectedDirectory = state.previousDataDirectory || state.legacyDataDirectory;
    const candidate = elements.directory.value;
    const acknowledgementRequired = !!protectedDirectory && !samePath(candidate, protectedDirectory);

    elements.directory.disabled = active;
    elements.choose.disabled = active;
    elements.useDefault.disabled = active;
    elements.acknowledge.disabled = active;
    elements.useLegacy.hidden = !state.legacyDataDirectory || samePath(candidate, state.legacyDataDirectory);
    elements.useLegacy.disabled = active;

    elements.start.disabled = active
      || !state.projectRoot
      || (acknowledgementRequired && !elements.acknowledge.checked);
    elements.start.textContent = wizard.devBypass ? '保存并启动' : '继续 · 环境自检';
    elements.devBypass.hidden = !wizard.devBypass;
    elements.devBypass.disabled = active || !state.projectRoot;
    elements.openData.disabled = active || !state.dataDirectory;

    // T-040：运行时与模型根只读展示，值全部来自主进程的唯一解析结果，本页不做任何推断。
    elements.dataPath.textContent = state.dataDirectory || '—';
    elements.runtimePath.textContent = wizard.runtimeDirectory || '—';
    elements.modelsPath.textContent = wizard.modelsDirectory || '—';
    elements.runtimeHelp.textContent = runtimeHelpText(wizard);
    const ignored = Array.isArray(wizard.ignoredRootEnv) ? wizard.ignoredRootEnv : [];
    elements.runtimeSourceNote.hidden = ignored.length === 0;
    elements.runtimeSourceNote.textContent = ignored.length
      ? `安装态固定使用上述目录，已忽略环境变量 ${ignored.join('、')}。`
      : '';
    elements.runtimeUsage.textContent = runtimeUsageText(wizard);
    renderLegacyData(wizard);

    elements.switchWarning.hidden = !acknowledgementRequired;
    if (acknowledgementRequired) {
      elements.switchExplanation.textContent = `原数据目录：${protectedDirectory}。新目录：${candidate || '尚未填写'}。`;
    }
  }

  /** 只读说明按来源换一句；① 不提供选择/编辑/恢复默认控件。 */
  function runtimeHelpText(wizard) {
    if (wizard.runtimeDirectorySource === 'packaged') {
      return '固定在安装目录，仅 runtime 与 models 可写；向导内只读。';
    }
    if (wizard.runtimeDirectorySource === 'env') {
      return '由开发环境变量指定，向导内只读；安装版固定在安装目录。';
    }
    return '开发态缺省位置（源码树），向导内只读；安装版固定在安装目录。';
  }

  /** 旧数据只读提示：只列路径（textContent 写入即 HTML 转义），不提供删除/迁移。 */
  function renderLegacyData(wizard) {
    const paths = Array.isArray(wizard.legacyDataPaths) ? wizard.legacyDataPaths.slice(0, 3) : [];
    elements.legacyNote.hidden = paths.length === 0;
    elements.legacyPaths.replaceChildren();
    for (const item of paths) {
      const row = document.createElement('p');
      row.className = 'mono';
      row.textContent = item;
      elements.legacyPaths.append(row);
    }
  }

  function runtimeUsageText(wizard) {
    const used = wizard.runtimeDirectoryUsedBytes;
    const free = wizard.runtimeDirectoryFreeBytes;
    const parts = [used === null || used === undefined
      ? '占用：目录过大，本次未统计'
      : `已占用 ${formatBytes(used)}`];
    parts.push(free >= 0 ? `所在盘剩余 ${formatBytes(free)}` : '所在盘剩余：未知');
    return `${parts.join(' · ')}。`;
  }

  /* -------------------------------------------------------- ② 环境自检 */

  const RUNTIME_STEP_LABELS = { runtime_server: 'server', runtime_asr: 'asr', runtime_tts: 'tts' };

  /**
   * 计划里 `ready === false` 的运行时步骤（server / asr / tts）。
   * 只认明确的 false：`undefined` 表示该步骤不适用（模型步骤、旧主进程），不当作未安装。
   */
  function missingRuntimeSteps(wizard) {
    const plan = wizard.plan ? wizard.plan.value : null;
    if (!plan || !Array.isArray(plan.steps)) return [];
    const missing = [];
    for (const step of plan.steps) {
      if (!step || typeof step.step_id !== 'string') continue;
      if (!step.step_id.startsWith('runtime_')) continue;
      if (step.ready !== false) continue;
      missing.push(RUNTIME_STEP_LABELS[step.step_id] || step.step_id.slice('runtime_'.length));
    }
    return missing;
  }

  function renderChecks(wizard) {
    const checks = wizard.checks;
    const report = checks.report;
    elements.checkList.replaceChildren();

    if (checks.state === 'running') {
      elements.checkSummary.textContent = '正在逐项检测（显卡与磁盘探测需要几秒）…';
      elements.checkTime.textContent = '';
    } else if (!report) {
      elements.checkSummary.textContent = '尚未检测。';
      elements.checkTime.textContent = '';
    } else {
      const counts = { PASS: 0, WARN: 0, FAIL: 0, UNKNOWN: 0 };
      for (const item of report.items) counts[item.status] = (counts[item.status] || 0) + 1;
      const parts = [`${counts.PASS} 项通过`];
      if (counts.WARN) parts.push(`${counts.WARN} 项警告`);
      if (counts.FAIL) parts.push(`${counts.FAIL} 项未通过`);
      if (counts.UNKNOWN) parts.push(`${counts.UNKNOWN} 项无法判定`);
      elements.checkSummary.textContent = report.ok
        ? `${parts.join(' · ')}；必需项全部通过，可以继续。`
        : `${parts.join(' · ')}；必需项仍需处理。`;
      elements.checkTime.textContent = report.generated_at ? `检测于 ${shortTime(report.generated_at)}` : '';
    }

    if (checks.error) {
      fillIssue(elements.checkError, elements.checkErrorMessage, elements.checkErrorRecovery, checks.error.message, checks.error.recovery);
    } else {
      elements.checkError.hidden = true;
    }

    if (report) {
      for (const item of report.items) {
        const row = document.createElement('li');
        row.dataset.status = item.status;
        const status = document.createElement('span');
        status.className = 'check-status';
        status.textContent = item.status;
        const label = document.createElement('span');
        label.className = 'check-label';
        label.textContent = item.label || item.id;
        if (!item.required) {
          const optional = document.createElement('span');
          optional.className = 'check-optional';
          optional.textContent = '可选，不阻断';
          label.append(optional);
        }
        const detail = document.createElement('span');
        detail.className = 'check-detail';
        detail.textContent = item.detail || '';
        row.append(status, label, detail);
        if (item.recovery && item.status !== 'PASS') {
          const recovery = document.createElement('span');
          recovery.className = 'check-recovery';
          recovery.textContent = item.recovery;
          row.append(recovery);
        }
        elements.checkList.append(row);
      }
    }

    // 只做告知：plan 的 runtime_*.ready 明确为 false 时才提示，检查通过≠运行时已装。
    // 不参与 checksGate，也不影响上一步/下一步可用性（T-037 §1 不变）。
    // 装过之后 plan 快照可能过期（main 只在换目录时作废计划），那时宁可不提示。
    const planFresh = wizard.install.state === 'idle';
    const missingRuntime = planFresh ? missingRuntimeSteps(wizard) : [];
    const missingText = missingRuntime.length ? `${missingRuntime.join(' / ')} 将在第③步创建。` : '';
    elements.runtimeHint.hidden = missingRuntime.length === 0;
    elements.runtimeHintText.textContent = (missingRuntime.length && report && report.ok)
      ? `${missingText}自检通过只说明本机具备安装条件，不代表运行时已经装好。`
      : missingText;

    // 放行判定只读 main 计算的 checksGate，渲染层不二次分类（T-037 §1）。
    const gate = wizard.checksGate;
    const labelOf = (id) => {
      const item = report ? report.items.find((entry) => entry.id === id) : null;
      return item ? item.label || item.id : id;
    };
    elements.checksNext.disabled = busy || !gate.canAdvanceToInstall;
    elements.checksNext.textContent = gate.nextLabel;
    elements.recheck.disabled = busy || checks.state === 'running';
    elements.checksBack.disabled = busy || checks.state === 'running';

    const mustFix = gate.nonInstallableFail.concat(gate.unknown);
    if (checks.state === 'running') {
      elements.checksBlocker.hidden = true;
      elements.checksBlocker.textContent = '';
    } else if (!gate.canAdvanceToInstall) {
      elements.checksBlocker.hidden = false;
      elements.checksBlocker.dataset.tone = 'blocked';
      elements.checksBlocker.textContent = mustFix.length
        ? `必须先处理：${mustFix.map(labelOf).join('、')}。${gate.nextLabel}`
        : gate.nextLabel;
    } else if (gate.installableFail.length) {
      elements.checksBlocker.hidden = false;
      elements.checksBlocker.dataset.tone = 'pending-install';
      elements.checksBlocker.textContent = `第③步勾选同意后可自动安装/下载：${gate.installableFail.map(labelOf).join('、')}。`;
    } else {
      elements.checksBlocker.hidden = true;
      elements.checksBlocker.textContent = '';
      elements.checksBlocker.dataset.tone = '';
    }
  }

  /* ------------------------------------------------------ ③ 安装与下载 */

  function renderPlan(wizard) {
    const plan = wizard.plan;
    const value = plan.value;
    elements.planLoading.hidden = plan.state !== 'loading';
    // 计划块只在“未开始”时展示：安装中/失败后由下方进度与错误块接管，避免同一屏出现两个主操作。
    elements.planContent.hidden = plan.state !== 'ready' || !value || wizard.install.state !== 'idle';
    elements.planError.hidden = !plan.error;
    if (plan.error) fillIssue(elements.planError, elements.planErrorMessage, elements.planErrorRecovery, plan.error.message, plan.error.recovery);
    elements.planReload.disabled = busy || plan.state === 'loading';
    elements.planReload.hidden = plan.state === 'ready' && !!value && value.executable;

    const totalBytes = value
      ? value.steps.reduce((sum, step) => sum + (typeof step.estimated_bytes === 'number' ? step.estimated_bytes : 0), 0)
      : 0;
    elements.planTotal.textContent = formatBytes(totalBytes);

    if (value) {
      const lines = [];
      if (value.index_url) lines.push(`pip 索引 ${value.index_url}`);
      if (value.hf_endpoint) lines.push(`模型源 ${value.hf_endpoint}`);
      lines.push(`运行时写入 ${value.runtime_root}`);
      // T-040：模型根独立，不能再用数据目录代表模型卷。
      lines.push(`模型写入 ${value.models_root || value.data_directory}`);
      lines.push(`任务与音色 ${value.data_directory}`);
      elements.planSources.textContent = lines.join(LINE_BREAK);
    }

    elements.planDisk.replaceChildren();
    for (const volume of plan.disk || []) {
      const row = document.createElement('li');
      row.dataset.enough = String(!!volume.sufficient);
      const label = document.createElement('span');
      label.className = 'disk-label';
      label.textContent = volume.label;
      const numbers = document.createElement('span');
      numbers.className = 'disk-value';
      numbers.textContent = volume.sufficient
        ? `可用 ${formatBytes(volume.freeBytes)} / 需要 ${formatBytes(volume.requiredBytes)}`
        : `只剩 ${formatBytes(volume.freeBytes)}，需要 ${formatBytes(volume.requiredBytes)}`;
      const pathNode = document.createElement('span');
      pathNode.className = 'disk-path';
      pathNode.textContent = volume.path;
      row.append(label, numbers, pathNode);
      elements.planDisk.append(row);
    }

    elements.planSteps.replaceChildren();
    for (const step of value ? value.steps : []) {
      const row = document.createElement('li');
      const title = document.createElement('span');
      title.className = 'plan-step-title';
      title.textContent = step.title;
      const size = document.createElement('span');
      size.className = 'plan-step-size';
      size.textContent = typeof step.estimated_bytes === 'number'
        ? formatBytes(step.estimated_bytes)
        : '体积未知';
      const target = document.createElement('span');
      target.className = 'plan-step-target';
      target.textContent = `${WRITE_TARGET_LABELS[step.writes] || '目标未知'}：${step.target}`;
      row.append(title, size, target);
      elements.planSteps.append(row);
    }

    const blocked = !!value && (!value.executable || !!value.blocked_reason);
    if (blocked) {
      fillIssue(elements.planError, elements.planErrorMessage, elements.planErrorRecovery, value.blocked_message || '当前环境无法执行安装计划。', '按上面自检结果处理后重新加载计划。');
    }
    const consented = !!value && !!wizard.consent && wizard.consent.planId === value.plan_id;
    elements.consent.checked = consented;
    elements.consent.disabled = busy || !value || blocked;
    elements.installStart.disabled = busy || !value || blocked || !consented;
  }

  function renderInstall(wizard) {
    const install = wizard.install;
    const plan = wizard.plan.value;
    const gate = wizard.checksGate;
    const running = install.state === 'running';
    const progress = install.progress;
    const remaining = gate.installableFail.length + gate.nonInstallableFail.length + gate.unknown.length;
    const mustFixFirst = gate.nonInstallableFail.length > 0 || gate.unknown.length > 0;
    const succeededWithRemaining = install.state === 'succeeded' && remaining > 0;
    const overall = install.state === 'succeeded'
      ? 100
      : running || install.state === 'failed' || install.state === 'cancelled'
        ? Math.max(0, Math.min(100, progress ? progress.percent : 0))
        : 0;

    elements.installRun.hidden = install.state === 'idle';
    elements.installFill.style.width = `${overall}%`;
    elements.installFill.parentElement?.setAttribute('data-state', install.state);
    elements.installOverall.setAttribute('aria-valuenow', String(Math.round(overall)));
    elements.installPercent.textContent = `${Math.round(overall)}%`;

    if (running && progress) {
      const current = install.steps.find((step) => step.step_id === progress.step_id);
      elements.installPhase.textContent = `第 ${progress.step_index}/${progress.step_total} 步 · ${current ? current.title : progress.step_id}`;
      elements.installMessage.textContent = progress.message || '正在执行…';
    } else if (succeededWithRemaining) {
      elements.installPhase.textContent = '安装完成 · 自动重检仍有未通过项';
      elements.installMessage.textContent = '已自动重新自检；按下方提示修复安装环境后重试安装，或返回第②步处理。';
    } else if (install.state === 'succeeded') {
      elements.installPhase.textContent = '安装完成';
      elements.installMessage.textContent = '全部步骤已完成，正在核对环境…';
    } else if (install.state === 'failed') {
      elements.installPhase.textContent = '安装中断';
      elements.installMessage.textContent = '先按下方错误信息与日志修复安装环境或安装包，修复后再重试。';
    } else if (install.state === 'cancelled') {
      elements.installPhase.textContent = '已取消';
      elements.installMessage.textContent = '已取消本次安装，可重新开始。';
    } else {
      elements.installPhase.textContent = '尚未开始';
      elements.installMessage.textContent = '勾选同意后点击“开始安装”。';
    }

    elements.installNotice.hidden = !install.notice;
    elements.installNotice.textContent = install.notice || '';

    elements.installSteps.replaceChildren();
    const rows = install.steps.length
      ? install.steps
      : (plan ? plan.steps.map((step) => ({ step_id: step.step_id, title: step.title, percent: 0, phase: 'pending', message: '' })) : []);
    for (const step of rows) {
      const row = document.createElement('li');
      row.dataset.phase = step.phase;
      const title = document.createElement('span');
      title.className = 'install-step-title';
      title.textContent = step.title;
      const percent = document.createElement('span');
      percent.className = 'install-step-percent';
      percent.textContent = step.phase === 'done'
        ? '完成'
        : step.phase === 'error'
          ? '失败'
          : step.phase === 'pending'
            ? '等待'
            : `${Math.round(step.percent)}%`;
      row.append(title, percent);
      if (step.message) {
        const message = document.createElement('span');
        message.className = 'install-step-message';
        message.textContent = step.message;
        row.append(message);
      }
      elements.installSteps.append(row);
    }

    elements.installLog.textContent = install.logTail.length ? install.logTail.join('\n') : '等待安装输出…';
    elements.installLog.scrollTop = elements.installLog.scrollHeight;

    elements.installError.hidden = !install.error;
    if (install.error) {
      elements.installErrorTitle.textContent = install.result && install.result.code
        ? `安装未完成 · ${install.result.code}`
        : '安装未完成';
      fillIssue(
        elements.installError,
        elements.installErrorMessage,
        elements.installErrorRecovery,
        install.error.message,
        install.error.recovery,
      );
    }
    elements.installCancel.hidden = !running;
    // T-037 §2：③ 完成后自动重检；仍缺项时留在③，只剩可安装类 → “重试安装”，否则“返回第②步”。
    elements.installRetry.hidden = install.state !== 'failed' && install.state !== 'cancelled' && !succeededWithRemaining;
    elements.installRetry.textContent = succeededWithRemaining && mustFixFirst
      ? '返回第②步按提示修复'
      : '重试安装';
    elements.installCancel.disabled = !running;
    elements.installRetry.disabled = busy || running;
  }

  /* ------------------------------------------------------------ ④ 完成 */

  function renderComplete(wizard) {
    elements.completeData.textContent = state.dataDirectory || '—';
    elements.completeModels.textContent = wizard.modelsDirectory || '—';
    elements.completeMarker.textContent = wizard.onboardingCompleted
      ? `已写入（${shortTime(wizard.onboardingCompletedAt)}）`
      : '尚未写入';
    const report = wizard.checks.report;
    const blocking = report
      ? report.items.filter((item) => item.required && (item.status === 'FAIL' || item.status === 'UNKNOWN'))
      : [];
    const showIssue = blocking.length > 0;
    elements.completeIssue.hidden = !showIssue;
    if (showIssue) {
      elements.completeIssueMessage.textContent = blocking.map((item) => `${item.label}：${item.status}`).join('；');
      elements.completeIssueRecovery.textContent = '按各项提示处理后重新检测；若仍不通过，重启应用会回到第②步自检。';
    }
    elements.enterWorkbench.disabled = busy || state.phase === 'starting' || state.phase === 'ready';
    elements.enterWorkbench.textContent = state.phase === 'starting' ? '正在启动本地服务…' : '启动本地服务并进入工作台';
    elements.completeRerun.disabled = busy || wizard.checks.state === 'running';
  }

  function renderGlobalIssue() {
    const issue = transientIssue
      || (state.issue && (state.phase === 'error' || state.phase === 'checking') ? state.issue : null);
    elements.globalIssue.hidden = !issue;
    if (!issue) return;
    elements.globalIssueTitle.textContent = transientIssue ? '操作未完成' : '无法继续';
    elements.globalIssueMessage.textContent = issue.message || '';
    elements.globalIssueRecovery.textContent = issue.recovery || '';
  }

  function render(next) {
    state = next;
    const wizard = state.wizard;
    if (stepOverride && stepOverride.from !== wizard.step) stepOverride = null;
    const previousStep = viewStep;
    viewStep = stepOverride ? stepOverride.to : wizard.step;
    if (previousStep !== viewStep) {
      checkRequested = false;
      planRequested = false;
      planHintRequested = false;
      transientIssue = null;
      directoryDirty = false;
    }
    if (!directoryDirty) elements.directory.value = state.dataDirectory || state.defaultDataDirectory || '';
    for (const [step, panel] of Object.entries(PANELS)) {
      if (panel) panel.hidden = step !== viewStep;
    }
    renderSteps(wizard);
    renderData(wizard);
    renderChecks(wizard);
    renderPlan(wizard);
    renderInstall(wizard);
    renderComplete(wizard);
    renderGlobalIssue();
    if (viewStep === 'checks') {
      maybeAutoCheck();
      maybeReadPlanForHint();
    }
    if (viewStep === 'install') maybeAutoPlan();
  }

  /* ---------------------------------------------------------- 交互动作 */

  async function invoke(task, label) {
    if (busy) return;
    busy = true;
    transientIssue = null;
    try {
      await task();
    } catch (error) {
      transientIssue = {
        message: errorMessage(error),
        recovery: '按提示处理后重试；若问题持续，请关闭应用后重新启动。',
      };
    } finally {
      busy = false;
      if (state) render(state);
      else renderGlobalIssue();
    }
    if (!state) return;
    if (transientIssue) {
      elements.globalIssue.hidden = false;
      elements.globalIssueTitle.textContent = `${label}未完成`;
      elements.globalIssueMessage.textContent = transientIssue.message;
      elements.globalIssueRecovery.textContent = transientIssue.recovery;
    }
  }

  async function maybeAutoCheck() {
    if (checkRequested || !state) return;
    if (state.wizard.checks.state !== 'idle') return;
    checkRequested = true;
    await invoke(() => window.studyHackDesktop.runEnvironmentCheck(), '环境自检');
  }

  async function maybeAutoPlan() {
    if (planRequested || !state) return;
    if (state.wizard.plan.state !== 'idle' && state.wizard.plan.state !== 'error') return;
    if (state.wizard.install.state === 'running') return;
    planRequested = true;
    await invoke(() => window.studyHackDesktop.loadInstallPlan(), '读取安装计划');
  }

  /**
   * ② 静默读取一次安装计划，只为“运行时环境尚未安装”告知条。
   * 走 ③ 同一个只读通道与同一份快照；等自检结束再读，避免两个 Python 探测并发。
   * 失败（含旧主进程没有 plan 通道/ready 字段）一律静默：不弹全局提示、不重试、不改按钮。
   */
  async function maybeReadPlanForHint() {
    if (planHintRequested || !state) return;
    const wizard = state.wizard;
    // 已有快照（③ 读过）直接用；loading/error 不重试，③ 自会按原流程处理。
    if (wizard.plan.state !== 'idle') return;
    if (wizard.install.state === 'running') return;
    if (wizard.checks.state !== 'done' && wizard.checks.state !== 'error') return;
    planHintRequested = true;
    try {
      await window.studyHackDesktop.loadInstallPlan();
    } catch {
      // 静默：② 保持与改动前完全一致（无提示）。
    }
  }

  /* ------------------------------------------------------------ 事件绑定 */

  function currentDirectory() {
    return (elements.directory.value || '').trim();
  }

  function submitData() {
    const directory = currentDirectory();
    if (!directory) {
      transientIssue = { message: '请填写数据目录。', recovery: '点击“选择目录…”挑选一个空目录，或使用默认位置。' };
      renderGlobalIssue();
      return;
    }
    directoryDirty = false;
    // T-040：① 只保存数据目录；运行时与模型根固定，不在本页提交。
    invoke(
      () => window.studyHackDesktop.useDataDirectory(directory, elements.acknowledge.checked),
      '保存目录设置',
    );
  }

  function bind() {
    elements.directory.addEventListener('input', () => {
      directoryDirty = true;
      if (state) render(state);
    });
    elements.form.addEventListener('submit', (event) => {
      event.preventDefault();
      submitData();
    });
    elements.start.addEventListener('click', (event) => {
      event.preventDefault();
      submitData();
    });
    elements.devBypass.addEventListener('click', (event) => {
      event.preventDefault();
      submitData();
    });
    elements.choose.addEventListener('click', () => {
      invoke(async () => {
        const chosen = await window.studyHackDesktop.chooseDataDirectory();
        if (chosen) {
          directoryDirty = true;
          elements.directory.value = chosen;
        }
      }, '选择目录');
    });
    elements.useDefault.addEventListener('click', () => {
      directoryDirty = true;
      elements.directory.value = state ? state.defaultDataDirectory : '';
      if (state) render(state);
    });
    elements.useLegacy.addEventListener('click', () => {
      if (!state || !state.legacyDataDirectory) return;
      directoryDirty = true;
      elements.directory.value = state.legacyDataDirectory;
      render(state);
    });
    elements.acknowledge.addEventListener('change', () => {
      if (state) render(state);
    });

    elements.checksBack.addEventListener('click', () => invoke(() => window.studyHackDesktop.reopenSetup(), '返回上一步'));
    elements.recheck.addEventListener('click', () => invoke(() => window.studyHackDesktop.runEnvironmentCheck(), '重新检测'));
    elements.checksNext.addEventListener('click', () => {
      if (!state || !state.wizard.checksGate.canAdvanceToInstall) return;
      stepOverride = { from: state.wizard.step, to: 'install' };
      render(state);
    });

    elements.planReload.addEventListener('click', () => {
      planRequested = false;
      invoke(() => window.studyHackDesktop.loadInstallPlan(), '读取安装计划');
    });
    elements.consent.addEventListener('change', () => {
      const plan = state && state.wizard.plan.value;
      if (!plan) return;
      invoke(() => window.studyHackDesktop.grantInstallConsent(plan.plan_id, elements.consent.checked), '记录同意');
    });
    elements.installStart.addEventListener('click', () => {
      const plan = state && state.wizard.plan.value;
      if (!plan) return;
      invoke(async () => {
        await window.studyHackDesktop.startInstall(plan.plan_id);
      }, '开始安装');
    });
    elements.installCancel.addEventListener('click', () => {
      const runId = state && state.wizard.install.runId;
      if (!runId) return;
      invoke(() => window.studyHackDesktop.cancelInstall(runId), '取消安装');
    });
    elements.installRetry.addEventListener('click', () => {
      if (!state) return;
      const gate = state.wizard.checksGate;
      const succeeded = state.wizard.install.state === 'succeeded';
      const mustFixFirst = gate.nonInstallableFail.length > 0 || gate.unknown.length > 0;
      if (succeeded && mustFixFirst) {
        // 剩余非安装类项：留在向导内回第②步按提示修复，不提供跳过。
        stepOverride = { from: state.wizard.step, to: 'checks' };
        render(state);
        return;
      }
      planRequested = false;
      invoke(() => window.studyHackDesktop.loadInstallPlan(), '重新读取计划');
    });

    elements.completeRerun.addEventListener('click', () => invoke(() => window.studyHackDesktop.runEnvironmentCheck(), '重新检测'));
    elements.enterWorkbench.addEventListener('click', () => invoke(() => window.studyHackDesktop.retry(), '启动本地服务'));

    elements.openData.addEventListener('click', () => invoke(() => window.studyHackDesktop.openDataDirectory(), '打开数据目录'));
    elements.quit.addEventListener('click', () => invoke(() => window.studyHackDesktop.quit(), '退出'));
  }

  /* -------------------------------------------------------------- 启动 */

  function applyProgress(progress) {
    if (!state || !progress) return;
    if (state.wizard.install.runId && progress.run_id !== state.wizard.install.runId) return;
    state = {
      ...state,
      wizard: {
        ...state.wizard,
        install: { ...state.wizard.install, state: 'running', progress },
      },
    };
    renderInstall(state.wizard);
  }

  async function boot() {
    const bridge = window.studyHackDesktop;
    if (!bridge) return;
    bind();
    window.addEventListener('studyhack:setup-state', (event) => {
      if (event.detail) render(event.detail);
    });
    window.addEventListener('studyhack:setup-progress', (event) => applyProgress(event.detail));
    try {
      render(await bridge.getState());
    } catch (error) {
      transientIssue = { message: errorMessage(error), recovery: '请关闭应用后重新启动。' };
      renderGlobalIssue();
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
