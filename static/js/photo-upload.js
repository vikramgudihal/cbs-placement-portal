/**
 * Fast, Mobile- & Desktop-Safe Profile Photo Validator, Optimizer & AJAX Uploader
 * Enforces 3 MB max limit (matching MAX_AVATAR_SIZE in app.py), gives instant preview +
 * loading spinner, compresses large <=3MB mobile camera images via Canvas for <0.5s uploads,
 * and saves immediately via AJAX without blocking wizard navigation.
 */
(function (global) {
  'use strict';

  var MAX_AVATAR_BYTES = 3 * 1024 * 1024; // 3 MB strict limit
  var COMPRESS_THRESHOLD_BYTES = 160 * 1024; // Optimize photos > 160 KB
  var MAX_DIMENSION_PX = 720;
  var ALLOWED_EXTS = { jpg: true, jpeg: true, png: true, webp: true };
  var ALLOWED_MIMES = {
    'image/jpeg': true,
    'image/jpg': true,
    'image/png': true,
    'image/webp': true
  };

  function formatBytes(bytes) {
    if (!bytes || bytes < 1024) return (bytes || 0) + ' B';
    if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function getFileExt(name) {
    var s = String(name || '');
    var idx = s.lastIndexOf('.');
    return idx >= 0 ? s.slice(idx + 1).toLowerCase() : '';
  }

  function sanitizeUploadName(file, forceExt) {
    var base = String((file && file.name) || 'profile_photo')
      .replace(/\.[^.]+$/, '')
      .replace(/[^a-zA-Z0-9_-]+/g, '_')
      .slice(0, 40) || 'profile_photo';
    if (forceExt) return base + '.' + forceExt;
    var ext = getFileExt(file && file.name);
    if (ALLOWED_EXTS[ext]) return base + '.' + ext;
    var mime = String((file && file.type) || '').toLowerCase();
    if (mime === 'image/png') return base + '.png';
    if (mime === 'image/webp') return base + '.webp';
    return base + '.jpg';
  }

  function validatePhotoFile(file) {
    if (!file) {
      return { ok: false, error: 'Please select a photo file to upload.' };
    }
    var ext = getFileExt(file.name);
    var mime = String(file.type || '').toLowerCase();
    var validType = (ext && ALLOWED_EXTS[ext]) || (!ext && ALLOWED_MIMES[mime]) || (ALLOWED_MIMES[mime] && ALLOWED_EXTS[ext]);
    if (ext && !ALLOWED_EXTS[ext]) {
      return {
        ok: false,
        error: 'Unsupported format (.' + ext + '). Please choose a JPG, PNG, or WEBP image (Max 3MB).'
      };
    }
    if (!validType) {
      return {
        ok: false,
        error: 'Unsupported image type. Please choose a JPG, PNG, or WEBP photo (Max 3MB).'
      };
    }
    if (!file.size || file.size <= 0) {
      return {
        ok: false,
        error: 'Selected image file appears empty. Please choose another photo.'
      };
    }
    if (file.size > MAX_AVATAR_BYTES) {
      return {
        ok: false,
        error: 'Image size (' + formatBytes(file.size) + ') exceeds the 3 MB max limit. Please choose a smaller photo under 3 MB.'
      };
    }
    return { ok: true };
  }

  function loadImageElement(file) {
    return new Promise(function (resolve, reject) {
      var settled = false;
      var timer = setTimeout(function () {
        if (!settled) {
          settled = true;
          reject(new Error('decode_timeout'));
        }
      }, 2500);

      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        URL.revokeObjectURL(url);
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          resolve(img);
        }
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(new Error('decode_failed'));
        }
      };
      img.src = url;
    });
  }

  function compressImageIfNeeded(file) {
    if (!file || file.size <= COMPRESS_THRESHOLD_BYTES) {
      return Promise.resolve({
        blob: file,
        uploadName: sanitizeUploadName(file),
        wasOptimized: false
      });
    }

    return loadImageElement(file)
      .then(function (img) {
        var width = img.naturalWidth || img.width || 0;
        var height = img.naturalHeight || img.height || 0;
        if (!width || !height) {
          return { blob: file, uploadName: sanitizeUploadName(file), wasOptimized: false };
        }
        var scale = Math.min(1, MAX_DIMENSION_PX / Math.max(width, height));
        var targetW = Math.max(1, Math.round(width * scale));
        var targetH = Math.max(1, Math.round(height * scale));

        var canvas = document.createElement('canvas');
        canvas.width = targetW;
        canvas.height = targetH;
        var ctx = canvas.getContext('2d');
        if (!ctx) {
          return { blob: file, uploadName: sanitizeUploadName(file), wasOptimized: false };
        }
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, targetW, targetH);
        ctx.drawImage(img, 0, 0, targetW, targetH);

        return new Promise(function (resolve) {
          if (!canvas.toBlob) {
            resolve({ blob: file, uploadName: sanitizeUploadName(file), wasOptimized: false });
            return;
          }
          canvas.toBlob(function (blob) {
            if (blob && blob.size > 0 && blob.size < file.size) {
              resolve({
                blob: blob,
                uploadName: sanitizeUploadName(file, 'jpg'),
                wasOptimized: true
              });
            } else {
              resolve({ blob: file, uploadName: sanitizeUploadName(file), wasOptimized: false });
            }
          }, 'image/jpeg', 0.85);
        });
      })
      .catch(function () {
        return {
          blob: file,
          uploadName: sanitizeUploadName(file),
          wasOptimized: false
        };
      });
  }

  function resolveCsrfToken(explicitToken) {
    if (explicitToken) return explicitToken;
    var input = document.querySelector('input[name="csrf_token"]');
    if (input && input.value) return input.value;
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? (meta.getAttribute('content') || '') : '';
  }

  function handleFileInputUpload(options) {
    var input = options && options.input;
    if (!input || !input.files || !input.files.length) return Promise.resolve(null);

    var file = input.files[0];
    var check = validatePhotoFile(file);
    if (!check.ok) {
      try { input.value = ''; } catch (e) {}
      if (typeof options.onError === 'function') options.onError(check.error);
      return Promise.resolve({ success: false, error: check.error });
    }

    var localPreviewUrl = '';
    try {
      localPreviewUrl = URL.createObjectURL(file);
    } catch (e) {}

    if (typeof options.onPreview === 'function' && localPreviewUrl) {
      options.onPreview({ previewUrl: localPreviewUrl, file: file });
    }
    if (typeof options.onStart === 'function') {
      options.onStart({ file: file, originalSizeText: formatBytes(file.size) });
    }

    var csrfToken = resolveCsrfToken(options.csrfToken);
    var uploadUrl = options.uploadUrl || '/profile/upload-photo';

    return compressImageIfNeeded(file)
      .then(function (prepared) {
        if (typeof options.onProgress === 'function') {
          options.onProgress(
            prepared.wasOptimized
              ? 'Uploading (' + formatBytes(prepared.blob.size) + ')...'
              : 'Uploading (' + formatBytes(file.size) + ')...'
          );
        }

        var fd = new FormData();
        if (csrfToken) fd.append('csrf_token', csrfToken);
        fd.append('profile_photo', prepared.blob, prepared.uploadName);

        return fetch(uploadUrl, {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'X-Requested-With': 'XMLHttpRequest',
            'Accept': 'application/json'
          },
          body: fd
        }).then(function (resp) {
          return resp.text().then(function (rawText) {
            var data = null;
            try {
              data = rawText ? JSON.parse(rawText) : null;
            } catch (e) {}

            if (!resp.ok || !data || !data.success) {
              var msg = (data && (data.error || data.message)) ||
                (resp.status === 413
                  ? 'Photo exceeds the 3 MB max limit. Please choose a smaller image.'
                  : 'Could not upload photo right now (HTTP ' + resp.status + '). Please try again.');
              throw new Error(msg);
            }

            try { input.value = ''; } catch (e) {}
            if (typeof options.onSuccess === 'function') {
              options.onSuccess(data, {
                originalBytes: file.size,
                uploadedBytes: prepared.blob.size,
                uploadedSizeText: formatBytes(prepared.blob.size),
                wasOptimized: prepared.wasOptimized,
                previewUrl: localPreviewUrl
              });
            }
            return data;
          });
        });
      })
      .catch(function (err) {
        try { input.value = ''; } catch (e) {}
        if (localPreviewUrl) {
          try { URL.revokeObjectURL(localPreviewUrl); } catch (e) {}
        }
        var errMsg = (err && err.message) ? err.message : 'Photo upload failed. Please try another JPG, PNG, or WEBP image (Max 3MB).';
        if (typeof options.onError === 'function') options.onError(errMsg);
        return { success: false, error: errMsg };
      });
  }

  function setStatusBox(ids, state, message) {
    var box = ids.boxId ? document.getElementById(ids.boxId) : null;
    var icon = ids.iconId ? document.getElementById(ids.iconId) : null;
    var text = ids.textId ? document.getElementById(ids.textId) : null;
    if (!box || !text) return;
    box.className = (ids.baseClass || 'photo-status-bar') + (state ? ' is-' + state : '');
    box.style.display = message ? 'flex' : 'none';
    text.textContent = message || '';
    if (icon) {
      if (state === 'loading') icon.className = 'ph-bold ph-spinner ph-spin';
      else if (state === 'success') icon.className = 'ph-bold ph-check-circle';
      else if (state === 'error') icon.className = 'ph-bold ph-warning-circle';
      else icon.className = 'ph-bold ph-info';
    }
  }

  function bindUploadWidget(input, cfg) {
    if (!input || !input.files || !input.files.length) return Promise.resolve(null);
    var img = cfg.imgId ? document.getElementById(cfg.imgId) : null;
    var ltr = cfg.letterId ? document.getElementById(cfg.letterId) : null;
    var spinner = cfg.spinnerId ? document.getElementById(cfg.spinnerId) : null;
    var btn = cfg.btnId ? document.getElementById(cfg.btnId) : null;
    var btnIcon = cfg.btnIconId ? document.getElementById(cfg.btnIconId) : null;
    var btnLbl = cfg.btnLabelId ? document.getElementById(cfg.btnLabelId) : null;
    var prevSavedSrc = (img && img.getAttribute('data-saved-src')) || '';

    function resetBusyUi() {
      if (spinner) spinner.style.display = 'none';
      if (btn) btn.classList.remove('is-uploading');
      if (btnIcon) btnIcon.className = 'ph-bold ph-camera';
    }

    return handleFileInputUpload({
      input: input,
      uploadUrl: cfg.uploadUrl || '/profile/upload-photo',
      onPreview: function (meta) {
        if (img && meta.previewUrl) {
          img.src = meta.previewUrl;
          img.style.display = 'block';
        }
        if (ltr) ltr.style.display = 'none';
      },
      onStart: function () {
        if (spinner) spinner.style.display = 'flex';
        if (btn) btn.classList.add('is-uploading');
        if (btnIcon) btnIcon.className = 'ph-bold ph-spinner ph-spin';
        if (btnLbl) btnLbl.textContent = 'Uploading...';
        setStatusBox(cfg.statusIds || {}, 'loading', cfg.loadingText || 'Optimizing & uploading photo...');
      },
      onProgress: function (msg) {
        setStatusBox(cfg.statusIds || {}, 'loading', msg);
      },
      onSuccess: function (data, meta) {
        resetBusyUi();
        if (btnLbl) btnLbl.textContent = cfg.changeLabel || 'Change Photo';
        var optNote = meta.wasOptimized
          ? ' (optimized to ' + meta.uploadedSizeText + ')'
          : ' (' + meta.uploadedSizeText + ')';
        setStatusBox(
          cfg.statusIds || {},
          'success',
          (cfg.successPrefix || 'Photo saved') + optNote + (cfg.successSuffix || '!')
        );
        if (data.photo_url && img) {
          img.setAttribute('data-saved-src', data.photo_url);
          var preload = new Image();
          preload.onload = function () {
            img.src = data.photo_url;
            if (meta.previewUrl) {
              try { URL.revokeObjectURL(meta.previewUrl); } catch (e) {}
            }
          };
          preload.src = data.photo_url;
        }
      },
      onError: function (errMsg) {
        resetBusyUi();
        if (btnLbl) btnLbl.textContent = prevSavedSrc ? (cfg.changeLabel || 'Change Photo') : (cfg.uploadLabel || 'Upload Photo');
        if (img) {
          if (prevSavedSrc) {
            img.src = prevSavedSrc;
            img.style.display = 'block';
            if (ltr) ltr.style.display = 'none';
          } else {
            img.src = '';
            img.style.display = 'none';
            if (ltr) ltr.style.display = 'inline';
          }
        }
        setStatusBox(cfg.statusIds || {}, 'error', errMsg);
      }
    });
  }

  global.CbsPhotoUploader = {
    MAX_AVATAR_BYTES: MAX_AVATAR_BYTES,
    formatBytes: formatBytes,
    validatePhotoFile: validatePhotoFile,
    uploadFromInput: handleFileInputUpload,
    bindUploadWidget: bindUploadWidget
  };
})(window);
