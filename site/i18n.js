(function () {
  "use strict";

  var STORAGE_KEY = "roshi_locale";
  var SUPPORTED = ["en", "es", "fr", "de", "ja", "ko", "zh", "ar", "pt", "hi"];
  var RTL = { ar: true };
  var LABELS = {
    en: "English",
    es: "Español",
    fr: "Français",
    de: "Deutsch",
    ja: "日本語",
    ko: "한국어",
    zh: "中文",
    ar: "العربية",
    pt: "Português",
    hi: "हिन्दी"
  };

  var STRINGS = {
    en: {
      skip_to_content: "Skip to main content",
      nav_overview: "Overview",
      nav_surfaces: "Multi-Channel & Uploads",
      nav_tools: "MCP Tools & CLI",
      nav_security: "Privacy & Safety",
      lang_label: "Language",
      menu_toggle: "Toggle navigation menu",
      surfaces_title: "Multi-User, Multi-Channel & Upload Pipeline",
      tools_title: "MCP Tools & Standalone CLI",
      security_title: "Privacy, Security & Local-First Guarantees",
      locale_announced: "Language switched to English"
    },
    es: {
      skip_to_content: "Saltar al contenido principal",
      nav_overview: "Resumen",
      nav_surfaces: "Multicanal y subidas",
      nav_tools: "Herramientas MCP y CLI",
      nav_security: "Privacidad y seguridad",
      lang_label: "Idioma",
      menu_toggle: "Alternar menú de navegación",
      surfaces_title: "Multiusuario, multicanal y canalización de subidas",
      tools_title: "Herramientas MCP y CLI independiente",
      security_title: "Privacidad, seguridad y garantías locales",
      locale_announced: "Idioma cambiado a Español"
    },
    fr: {
      skip_to_content: "Aller au contenu principal",
      nav_overview: "Aperçu",
      nav_surfaces: "Multi-chaînes et mises en ligne",
      nav_tools: "Outils MCP et CLI",
      nav_security: "Confidentialité et sécurité",
      lang_label: "Langue",
      menu_toggle: "Basculer le menu de navigation",
      surfaces_title: "Multi-utilisateurs, multi-chaînes et pipeline de mise en ligne",
      tools_title: "Outils MCP et CLI autonome",
      security_title: "Confidentialité, sécurité et garanties locales",
      locale_announced: "Langue changée en Français"
    },
    de: {
      skip_to_content: "Zum Hauptinhalt springen",
      nav_overview: "Übersicht",
      nav_surfaces: "Multi-Kanal & Uploads",
      nav_tools: "MCP-Tools & CLI",
      nav_security: "Datenschutz & Sicherheit",
      lang_label: "Sprache",
      menu_toggle: "Navigationsmenü umschalten",
      surfaces_title: "Multi-User-, Multi-Kanal- & Upload-Pipeline",
      tools_title: "MCP-Tools & eigenständige CLI",
      security_title: "Datenschutz, Sicherheit & lokale Garantien",
      locale_announced: "Sprache auf Deutsch umgestellt"
    },
    ja: {
      skip_to_content: "メインコンテンツへ移動",
      nav_overview: "概要",
      nav_surfaces: "マルチチャンネル＆アップロード",
      nav_tools: "MCP ツール & CLI",
      nav_security: "プライバシー＆安全性",
      lang_label: "言語",
      menu_toggle: "ナビゲーションメニューを切り替え",
      surfaces_title: "マルチユーザー・マルチチャンネル＆アップロード基盤",
      tools_title: "MCP ツール & スタンドアロン CLI",
      security_title: "プライバシー・セキュリティ＆ローカル保証",
      locale_announced: "言語を日本語に切り替えました"
    },
    ko: {
      skip_to_content: "본문으로 건너뛰기",
      nav_overview: "개요",
      nav_surfaces: "다중 채널 및 업로드",
      nav_tools: "MCP 도구 및 CLI",
      nav_security: "개인정보 및 보안",
      lang_label: "언어",
      menu_toggle: "탐색 메뉴 토글",
      surfaces_title: "다중 사용자, 다중 채널 및 업로드 파이프라인",
      tools_title: "MCP 도구 및 독립 실행형 CLI",
      security_title: "개인정보, 보안 및 로컬 우선 보장",
      locale_announced: "언어가 한국어로 변경되었습니다"
    },
    zh: {
      skip_to_content: "跳到主要内容",
      nav_overview: "概览",
      nav_surfaces: "多频道与上传",
      nav_tools: "MCP 工具与 CLI",
      nav_security: "隐私与安全",
      lang_label: "语言",
      menu_toggle: "切换导航菜单",
      surfaces_title: "多用户、多频道与上传流水线",
      tools_title: "MCP 工具与独立 CLI",
      security_title: "隐私、安全与本地优先保障",
      locale_announced: "语言已切换为中文"
    },
    ar: {
      skip_to_content: "تخطي إلى المحتوى الرئيسي",
      nav_overview: "نظرة عامة",
      nav_surfaces: "تعدد القنوات والرفع",
      nav_tools: "أدوات MCP وسطر الأوامر",
      nav_security: "الخصوصية والأمان",
      lang_label: "اللغة",
      menu_toggle: "تبديل قائمة التنقل",
      surfaces_title: "تعدد المستخدمين والقنوات ومسار الرفع",
      tools_title: "أدوات MCP وسطر الأوامر المستقل",
      security_title: "الخصوصية والأمان وضمانات التشغيل المحلي",
      locale_announced: "تم تغيير اللغة إلى العربية"
    },
    pt: {
      skip_to_content: "Ir para o conteúdo principal",
      nav_overview: "Visão geral",
      nav_surfaces: "Multicanal e envios",
      nav_tools: "Ferramentas MCP e CLI",
      nav_security: "Privacidade e segurança",
      lang_label: "Idioma",
      menu_toggle: "Alternar menu de navegação",
      surfaces_title: "Multiusuário, multicanal e pipeline de envios",
      tools_title: "Ferramentas MCP e CLI independente",
      security_title: "Privacidade, segurança e garantias locais",
      locale_announced: "Idioma alterado para Português"
    },
    hi: {
      skip_to_content: "मुख्य सामग्री पर जाएं",
      nav_overview: "सारांश",
      nav_surfaces: "मल्टी-चैनल और अपलोड",
      nav_tools: "MCP टूल्स और CLI",
      nav_security: "गोपनीयता और सुरक्षा",
      lang_label: "भाषा",
      menu_toggle: "नेविगेशन मेनू टॉगल करें",
      surfaces_title: "मल्टी-यूज़र, मल्टी-चैनल और अपलोड पाइपलाइन",
      tools_title: "MCP टूल्स और स्टैंडअलोन CLI",
      security_title: "गोपनीयता, सुरक्षा और स्थानीय गारंटी",
      locale_announced: "भाषा हिन्दी में बदली गई"
    }
  };

  function normalizeLocale(tag) {
    if (!tag) return "";
    var raw = String(tag).trim().replace(/_/g, "-");
    if (!raw) return "";
    try {
      if (typeof Intl !== "undefined" && typeof Intl.Locale === "function") {
        var loc = new Intl.Locale(raw);
        if (loc.language && SUPPORTED.indexOf(loc.language.toLowerCase()) !== -1) {
          return loc.language.toLowerCase();
        }
      }
    } catch (_) {}
    var base = raw.split("-")[0].toLowerCase();
    return SUPPORTED.indexOf(base) !== -1 ? base : "";
  }

  function resolveInitialLocale() {
    try {
      var qLang = normalizeLocale(new URLSearchParams(window.location.search || "").get("lang"));
      if (qLang) return qLang;
    } catch (_) {}
    try {
      var saved = normalizeLocale(window.localStorage.getItem(STORAGE_KEY));
      if (saved) return saved;
    } catch (_) {}
    try {
      var navList = [];
      if (Array.isArray(navigator.languages)) navList = navList.concat(navigator.languages);
      if (navigator.language) navList.push(navigator.language);
      for (var i = 0; i < navList.length; i++) {
        var matched = normalizeLocale(navList[i]);
        if (matched) return matched;
      }
    } catch (_) {}
    return "en";
  }

  function applyLocale(code, announce) {
    var locale = normalizeLocale(code) || "en";
    var dict = STRINGS[locale] || STRINGS.en;
    document.documentElement.lang = locale;
    document.documentElement.dir = RTL[locale] ? "rtl" : "ltr";

    var nodes = document.querySelectorAll("[data-i18n]");
    for (var i = 0; i < nodes.length; i++) {
      var key = nodes[i].getAttribute("data-i18n");
      if (key && dict[key]) nodes[i].textContent = dict[key];
    }

    var toggleBtn = document.getElementById("nav-toggle");
    if (toggleBtn && dict.menu_toggle) toggleBtn.setAttribute("aria-label", dict.menu_toggle);

    var sel = document.getElementById("site-lang-select");
    if (sel) {
      if (!sel.options.length) {
        SUPPORTED.forEach(function (c) {
          var opt = document.createElement("option");
          opt.value = c;
          opt.textContent = LABELS[c] || c;
          sel.appendChild(opt);
        });
      }
      sel.value = locale;
      sel.setAttribute("aria-label", dict.lang_label || "Language");
    }

    if (announce) {
      var status = document.getElementById("site-live-status");
      if (status) status.textContent = dict.locale_announced || ("Language: " + locale);
    }
    return locale;
  }

  function initNavDrawer() {
    var btn = document.getElementById("nav-toggle");
    var links = document.getElementById("nav-links");
    if (!btn || !links) return;
    function setOpen(open) {
      links.classList.toggle("open", !!open);
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    }
    btn.addEventListener("click", function () {
      setOpen(btn.getAttribute("aria-expanded") !== "true");
    });
    links.addEventListener("click", function (ev) {
      if (ev.target && ev.target.tagName === "A") setOpen(false);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && btn.getAttribute("aria-expanded") === "true") {
        setOpen(false);
        btn.focus();
      }
    });
  }

  function boot() {
    applyLocale(resolveInitialLocale(), false);
    var sel = document.getElementById("site-lang-select");
    if (sel) {
      sel.addEventListener("change", function () {
        var next = applyLocale(sel.value, true);
        try { window.localStorage.setItem(STORAGE_KEY, next); } catch (_) {}
      });
    }
    initNavDrawer();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
