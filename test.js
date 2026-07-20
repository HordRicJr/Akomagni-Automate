
        // ---------------------------------------------------------
        // QWebChannel Setup
        // ---------------------------------------------------------
        window.qbackend = null;
        if (typeof qt !== 'undefined' && qt.webChannelTransport) {
            new QWebChannel(qt.webChannelTransport, function(channel) {
                window.qbackend = channel.objects.backend;
                if (window.qbackend) {
                    window.qbackend.pageLoaded();
                }
            });
        }

        // ---------------------------------------------------------
        // Marked.js Configuration
        // ---------------------------------------------------------
        const renderer = new marked.Renderer();
        window.codeBlocks = {};

        const ICONS = {
            user: '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path><circle cx="12" cy="7" r="4"></circle></svg>',
            bot: '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="10" rx="2"></rect><circle cx="12" cy="5" r="2"></circle><path d="M12 7v4"></path><line x1="8" y1="16" x2="8" y2="16"></line><line x1="16" y1="16" x2="16" y2="16"></line></svg>',
            system: '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line></svg>',
            copy: '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>',
            undo: '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7v6h6"></path><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"></path></svg>',
            apply: '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"></polygon></svg>',
            brain: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 1.98-3A2.5 2.5 0 0 1 9.5 2Z"></path><path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-1.98-3A2.5 2.5 0 0 0 14.5 2Z"></path></svg>',
            edit: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"></path><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path></svg>',
            check: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>',
            x: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>'
        };

        const EMOJI_MAP = {
            '👤': ICONS.user,
            '🤖': ICONS.bot,
            '⚙️': ICONS.system,
            '🧠': ICONS.bot, 
            '👁️': ICONS.system,
            '⚠️': ICONS.system
        };

        renderer.code = function(code, info, isEscaped) {
            const lang = (info || '').match(/\S*/)[0];
            let filename = '';
            
            if (info && info.includes(':')) {
                const parts = info.split(':');
                filename = parts[1].trim();
            }
            
            const blockId = 'code-' + Math.random().toString(36).substr(2, 9);
            window.codeBlocks[blockId] = code;
            
            const highlighted = hljs.getLanguage(lang) 
                ? hljs.highlight(code, { language: lang }).value 
                : hljs.highlightAuto(code).value;
                
            const linesCount = code.split('\n').length;
                
            return `
                <div class="code-container">
                    <div class="code-header">
                        <div class="code-lang-info">
                            <span class="code-lang">${lang || 'text'}</span>
                            ${filename ? `<span class="code-file">${filename}</span>` : ''}
                            <span style="color:var(--text-secondary);font-size:11px;">(${linesCount} lignes)</span>
                        </div>
                        <div class="code-actions">
                            <button onclick="copyCode('${blockId}', this)">${ICONS.copy} Copier</button>
                            ${filename ? `<button onclick="undoCode('${filename}')" class="warning">${ICONS.undo} Annuler</button>` : ''}
                            <button onclick="applyCode('${blockId}', '${filename}')" class="primary">${ICONS.apply} Appliquer</button>
                        </div>
                    </div>
                    <pre><code class="hljs">${highlighted}</code></pre>
                </div>
            `;
        };

        marked.setOptions({
            renderer: renderer,
            breaks: true
        });

        // ---------------------------------------------------------
        // Actions
        // ---------------------------------------------------------
        function copyCode(id, btn) {
            navigator.clipboard.writeText(window.codeBlocks[id]).then(() => {
                const oldText = btn.innerText;
                btn.innerText = "✓ Copié";
                setTimeout(() => btn.innerText = oldText, 2000);
            });
        }
        
        function applyCode(id, filename) {
            if (window.qbackend) {
                window.qbackend.applyCode(window.codeBlocks[id], filename);
                alert("Patch en cours d'application...");
            } else {
                console.warn("Backend non connecté.");
            }
        }

        function undoCode(filename) {
            if (window.qbackend) {
                window.qbackend.undoCode(filename);
                alert("Restauration du backup en cours...");
            } else {
                console.warn("Backend non connecté.");
            }
        }

        // ---------------------------------------------------------
        // Chat API (called by Python)
        // ---------------------------------------------------------
        
        // Maps messageId -> raw markdown text
        window.messageContents = {};

        function scrollToBottom() {
            window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
        }

        function createMessage(msgId, role, name, icon) {
            const container = document.getElementById('chat-container');
            const msgDiv = document.createElement('div');
            msgDiv.className = `message ${role}`;
            msgDiv.id = `msg-${msgId}`;
            
            window.messageContents[msgId] = "";

            const svgIcon = EMOJI_MAP[icon] || icon;

            msgDiv.innerHTML = `
                <div class="avatar">${svgIcon}</div>
                <div class="content-wrapper">
                    <div class="header">
                        <span class="name">${name}</span>
                    </div>
                    <div class="body" id="body-${msgId}">
                        <span style="color:var(--text-secondary);font-style:italic;">...</span>
                    </div>
                </div>
            `;
            
            container.appendChild(msgDiv);
            scrollToBottom();
        }

        function escapeHtml(unsafe) {
            return unsafe
                .replace(/&/g, "&amp;")
                .replace(/</g, "&lt;")
                .replace(/>/g, "&gt;")
                .replace(/"/g, "&quot;")
                .replace(/'/g, "&#039;");
        }

        function _processMarkdown(rawText) {
            let processed = rawText;
            
            // Handle <think> tags dynamically
            processed = processed.replace(/<think>/g, '<div class="think-block"><div class="think-header">' + ICONS.brain + ' Réflexion en cours</div>');
            processed = processed.replace(/<\/think>/g, '</div>');
            
            // Extract diff format <<<< ==== >>>>
            // Regex match non-greedy
            const diffRegex = /<<<<\n([\s\S]*?)====\n([\s\S]*?)>>>>/g;
            processed = processed.replace(diffRegex, function(match, oldBlock, newBlock) {
                const oldLines = oldBlock.split('\n').filter(l => l.trim() || l.length > 0);
                const newLines = newBlock.split('\n').filter(l => l.trim() || l.length > 0);
                
                // NOTE: We don't have filename explicitly here since diff regex lacks it, 
                // but the backend diff_parser applies based on internal filepath.
                // We'll just provide an Appliquer button. Undo will be available on the full code block if any.
                let html = '<div class="diff-container">';
                html += '<div class="diff-header"><span style="display:flex;align-items:center;gap:5px;">' + ICONS.edit + ' Proposition de modification (Diff)</span>';
                html += '<div><button class="primary" onclick="alert(\\\'Les diffs sont gérés globalement par le backend. Appliquer le code entier ou le diff séparément.\\\')">' + ICONS.apply + ' Appliquer</button></div></div>';
                html += '<div class="diff-content">';
                
                // Old lines (Red)
                oldLines.forEach(line => {
                    html += `<div class="diff-line old"><span class="prefix">-</span><span>${escapeHtml(line)}</span></div>`;
                });
                
                // New lines (Green)
                newLines.forEach(line => {
                    html += `<div class="diff-line new"><span class="prefix">+</span><span>${escapeHtml(line)}</span></div>`;
                });
                
                html += '</div></div>';
                return html;
            });
            
            // Extract Smart Reviewer JSON
            const jsonRegex = /```(?:json)?\n?({\s*"approved"[\s\S]*?})\n?```/g;
            processed = processed.replace(jsonRegex, function(match, jsonStr) {
                try {
                    const data = JSON.parse(jsonStr);
                    const color = data.approved ? "#a6e3a1" : "#f38ba8";
                    const icon = data.approved ? ICONS.check + " APPROUVÉ" : ICONS.x + " CORRECTIONS REQUISES";
                    
                    let html = `<div style="border: 1px solid ${color}; border-radius: 6px; padding: 12px; margin: 10px 0; background: rgba(0,0,0,0.2);">`;
                    html += `<div style="font-weight: bold; color: ${color}; margin-bottom: 8px;">${icon} (Score: ${data.score || 'N/A'}/100)</div>`;
                    
                    if (data.metrics) {
                        html += `<div style="display: flex; gap: 15px; margin-bottom: 10px; font-size: 11px; flex-wrap: wrap;">`;
                        for (const [k, v] of Object.entries(data.metrics)) {
                            html += `<div><strong>${k}</strong>: ${v}%</div>`;
                        }
                        html += `</div>`;
                    }
                    
                    html += `<div style="font-size: 13px; color: var(--text-primary); margin-bottom: 8px;"><em>${escapeHtml(data.remarks)}</em></div>`;
                    
                    if (data.issues && data.issues.length > 0) {
                        html += `<ul style="color: #fab387; font-size: 12px; margin: 0; padding-left: 20px;">`;
                        data.issues.forEach(i => html += `<li>${escapeHtml(i)}</li>`);
                        html += `</ul>`;
                    }
                    
                    html += `</div>`;
                    return html;
                } catch(e) {
                    return match;
                }
            });
            
            // Fallback pour le JSON non entouré de backticks
            const rawJsonRegex = /(^{\s*"approved"[\s\S]*?})/g;
            if (!processed.includes("div style=\"border:")) {
                processed = processed.replace(rawJsonRegex, function(match, jsonStr) {
                    try {
                        const data = JSON.parse(jsonStr);
                        const color = data.approved ? "#a6e3a1" : "#f38ba8";
                        const icon = data.approved ? ICONS.check + " APPROUVÉ" : ICONS.x + " CORRECTIONS REQUISES";
                        
                        let html = `<div style="border: 1px solid ${color}; border-radius: 6px; padding: 12px; margin: 10px 0; background: rgba(0,0,0,0.2);">`;
                        html += `<div style="font-weight: bold; color: ${color}; margin-bottom: 8px;">${icon} (Score: ${data.score || 'N/A'}/100)</div>`;
                        html += `<div style="font-size: 13px; color: var(--text-primary); margin-bottom: 8px;"><em>${escapeHtml(data.remarks)}</em></div>`;
                        if (data.issues && data.issues.length > 0) {
                            html += `<ul style="color: #fab387; font-size: 12px; margin: 0; padding-left: 20px;">`;
                            data.issues.forEach(i => html += `<li>${escapeHtml(i)}</li>`);
                            html += `</ul>`;
                        }
                        html += `</div>`;
                        return html;
                    } catch(e) {
                        return match;
                    }
                });
            }
            
            return marked.parse(processed);
        }

        function appendChunk(msgId, chunkText) {
            const bodyDiv = document.getElementById(`body-${msgId}`);
            if (!bodyDiv) return;
            
            window.messageContents[msgId] += chunkText;
            bodyDiv.innerHTML = _processMarkdown(window.messageContents[msgId]);
            
            // Auto scroll only if we are near the bottom
            const isNearBottom = window.innerHeight + window.scrollY >= document.body.offsetHeight - 100;
            if (isNearBottom) {
                scrollToBottom();
            }
        }

        function updateMessage(msgId, fullText) {
            const bodyDiv = document.getElementById(`body-${msgId}`);
            if (!bodyDiv) return;
            
            window.messageContents[msgId] = fullText;
            bodyDiv.innerHTML = _processMarkdown(fullText);
            scrollToBottom();
        }

    