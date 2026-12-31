document.addEventListener('DOMContentLoaded', () => {
    console.log("DOM fully loaded and parsed");

    // --- Configuration ---
    let API_BASE_URL = ''; // 将根据用户配置的IP和端口动态设置
    const ORIGINAL_API_ENDPOINTS = {
        // --- GET Endpoints ---
        getConfig: `/api/config`,
        getStatus: `/api/status`,
        getHoldings: `/api/holdings`,
        getLogs: `/api/logs`,
        getPositionsAll: `/api/positions-all`, // 获取所有持仓数据
        getTradeRecords: `/api/trade-records`, // 获取交易记录
        getStockPool: `/api/stock_pool/list`,
        getMacdAdvice: `/api/macd/advice`,
        // --- POST Endpoints ---
        saveConfig: `/api/config/save`,
        checkConnection: '/api/connection/status',
        startMonitor: `/api/monitor/start`,
        stopMonitor: `/api/monitor/stop`,
        clearLogs: `/api/logs/clear`,
        clearCurrentData: `/api/data/clear_current`, 
        clearBuySellData: `/api/data/clear_buysell`, 
        importSavedData: `/api/data/import`,
        initHoldings: `/api/holdings/init`,
        executeBuy: `/api/actions/execute_buy`,
        updateHoldingParams: `/api/holdings/update`
    };
    // 工作用的API端点对象
    let API_ENDPOINTS = { ...ORIGINAL_API_ENDPOINTS };

    // HTML 转义：用于所有 innerHTML 拼接点，防止后端/用户可控数据触发 XSS。
    // 与日志块内的 escapeLogHtml 同实现；提升到顶部供全文件复用。
    function escapeHtml(value) {
        return String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        }[ch]));
    }

    // 轮询设置
    let POLLING_INTERVAL = 5000; // 默认5秒
    const ACTIVE_POLLING_INTERVAL = 3000; // 活跃状态：3秒
    const INACTIVE_POLLING_INTERVAL = 10000; // 非活跃状态：10秒
    let pollingIntervalId = null;
    let logRefreshIntervalId = null;
    let isMonitoring = false; // 兼容字段：全局自动操作总开关状态
    let isAutoTradingEnabled = false; // 非网格策略自动执行状态
    let isGridTradingEnabled = true; // 网格策略自动执行状态
    let isSimulationMode = false; // 模拟交易模式
    let isPageActive = true; // 页面活跃状态
    let userMonitoringIntent = null; // 用户自动操作总开关意图（点击按钮后）
    let userSimulationModeIntent = null; // 用户模拟/实盘切换意图
    let userAutoTradingIntent = null; // 用户自动交易开关意图
    let userGridTradingIntent = null; // 用户自动网格开关意图
    let isApiConnected = true; // API连接状态，初始假设已连接
    
    // 为不同类型的数据设置不同的刷新频率
    const DATA_REFRESH_INTERVALS = {
        status: 5000,     // 状态信息每5秒刷新一次
        holdings: 3000,   // 持仓列表每3秒刷新一次
        logs: 5000        // 日志每5秒刷新一次
    };

    // SSE连接
    let sseConnection = null;
    let sseHealthy = false; // SSE是否健康可用
    let sseHeartbeatTimer = null;
    let sseReconnectTimer = null;

    // SSE与轮询策略配置
    const SSE_HEARTBEAT_TIMEOUT = 15000;        // 15秒无消息视为异常
    const SSE_HEARTBEAT_CHECK_INTERVAL = 10000; // 10秒检查一次
    const HOLDINGS_POLL_INTERVAL_SSE_OK = 60000; // SSE正常时，持仓兜底轮询60秒
    const STATUS_POLL_INTERVAL_SSE_OK = 15000;   // SSE正常时，状态轮询15秒
    const LOGS_POLL_INTERVAL_SSE_OK = 15000;     // SSE正常时，日志轮询15秒
    const HOLDINGS_POLL_INTERVAL_SSE_DOWN = 10000; // SSE异常时，持仓轮询10秒
    const STATUS_POLL_INTERVAL_SSE_DOWN = 10000;   // SSE异常时，状态轮询10秒
    const LOGS_POLL_INTERVAL_SSE_DOWN = 10000;     // SSE异常时，日志轮询10秒
    
    // 数据版本号跟踪
    let currentDataVersions = {
        holdings: 0,
        logs: 0,
        status: 0
    };

    // 统一股票代码格式（处理前导零问题）
    function normalizeStockCode(code) {
        if (code === null || code === undefined) return '';
        const str = String(code).trim();
        if (!str) return '';
        // 提取6位数字（兼容 002441.SZ / SZ002441 / sh600519 等格式）
        const match = str.match(/(\d{6})/);
        if (match) return match[1];
        if (/^\d+$/.test(str)) return str.padStart(6, '0');
        return str;
    }

    function getSessionPriority(status) {
        if (!status) return 0;
        const s = String(status).toLowerCase();
        if (s === 'active') return 3;
        if (s === 'paused') return 2;
        return 1;
    }
    
    // 请求锁定状态 - 防止重复请求
    let requestLocks = {
        status: false,
        holdings: false,
        logs: false
    };
    
    // 最近一次显示刷新状态的时间戳
    let lastRefreshStatusShown = 0;
    
    // 最近数据更新时间戳
    let lastDataUpdateTimestamps = {
        status: 0,
        holdings: 0,
        logs: 0
    };

    // 参数范围
    let paramRanges = {};

    // 网格交易状态存储
    let gridTradingStatus = {};  // 格式: { stock_code: { sessionId, status, config, lastUpdate } }
    let gridDetailLastStockCode = null;
    let gridCenterPriceInputHandler = null;
    let gridAutoToggleHandler = null;

    // ============ 网格分级策略: 全局变量 ============
    let riskTemplates = {};  // 缓存风险模板数据

    // ============ 网格Tooltip: 数据缓存 ============
    let tooltipDataCache = {};  // 缓存tooltip数据
    const TOOLTIP_CACHE_TIME = 30000;  // 30秒缓存

    // --- DOM Element References ---
    const elements = {
        messageArea: document.getElementById('messageArea'),
        simulationModeWarning: document.getElementById('simulationModeWarning'),
        // 配置表单元素
        singleBuyAmount: document.getElementById('singleBuyAmount'),
        firstProfitSell: document.getElementById('firstProfitSell'),
        firstProfitSellEnabled: document.getElementById('firstProfitSellEnabled'),
        stockGainSellPencent: document.getElementById('stockGainSellPencent'),
        firstProfitSellPencent: document.getElementById('firstProfitSellPencent'),
        allowBuy: document.getElementById('allowBuy'),
        allowSell: document.getElementById('allowSell'),
        stopLossBuy: document.getElementById('stopLossBuy'),
        stopLossBuyEnabled: document.getElementById('stopLossBuyEnabled'),
        stockStopLoss: document.getElementById('stockStopLoss'),
        StopLossEnabled: document.getElementById('StopLossEnabled'),
        singleStockMaxPosition: document.getElementById('singleStockMaxPosition'),
        totalMaxPosition: document.getElementById('totalMaxPosition'),
        apiToken: document.getElementById('apiToken'),
        globalAutoOperation: document.getElementById('globalAutoOperation'),
        globalAllowBuySell: document.getElementById('globalAllowBuySell'),
        globalAllowGridTrading: document.getElementById('globalAllowGridTrading'),
        simulationMode: document.getElementById('simulationMode'),
        // 错误提示元素
        singleBuyAmountError: document.getElementById('singleBuyAmountError'),
        firstProfitSellError: document.getElementById('firstProfitSellError'),
        stockGainSellPencentError: document.getElementById('stockGainSellPencentError'),
        stopLossBuyError: document.getElementById('stopLossBuyError'),
        stockStopLossError: document.getElementById('stockStopLossError'),
        singleStockMaxPositionError: document.getElementById('singleStockMaxPositionError'),
        totalMaxPositionError: document.getElementById('totalMaxPositionError'),
        // 账户信息和状态
        accountId: document.getElementById('accountId'),
        availableBalance: document.getElementById('availableBalance'),
        maxHoldingValue: document.getElementById('maxHoldingValue'),
        totalAssets: document.getElementById('totalAssets'),
        lastUpdateTimestamp: document.getElementById('last-update-timestamp'),
        statusIndicator: document.getElementById('statusIndicator'),
        // 按钮
        toggleMonitorBtn: document.getElementById('toggleMonitorBtn'),
        saveConfigBtn: document.getElementById('saveConfigBtn'),
        clearLogBtn: document.getElementById('clearLogBtn'),
        clearCurrentDataBtn: document.getElementById('clearCurrentDataBtn'),
        clearBuySellDataBtn: document.getElementById('clearBuySellDataBtn'),
        importDataBtn: document.getElementById('importDataBtn'),
        initHoldingsBtn: document.getElementById('initHoldingsBtn'),
        executeBuyBtn: document.getElementById('executeBuyBtn'),
        // 买入设置
        buyStrategy: document.getElementById('buyStrategy'),
        buyQuantity: document.getElementById('buyQuantity'),
        // 持仓表格
        holdingsTableBody: document.getElementById('holdingsTableBody'),
        holdingsLoading: document.getElementById('holdingsLoading'),
        holdingsError: document.getElementById('holdingsError'),
        // 订单日志
        orderLog: document.getElementById('orderLog'),
        logLoading: document.getElementById('logLoading'),
        logError: document.getElementById('logError'),
        // 连接状态
        connectionStatus: document.getElementById('connectionStatus')
    };

    // --- 监听页面可见性变化 ---
    document.addEventListener('visibilitychange', () => {
        isPageActive = !document.hidden;
        
        // 如果轮询已启动，重新调整轮询间隔
        if (pollingIntervalId && isMonitoring) {
            stopPolling();
            startPolling();
        }

        if (logRefreshIntervalId) {
            startOrderLogRefresh();
        }
    });
    
    // --- 添加参数验证函数 ---
    function validateParameter(inputElement, errorElement, min, max, fieldName) {
        const value = parseFloat(inputElement.value);
        let errorMessage = "";
        
        if (isNaN(value)) {
            errorMessage = `${fieldName || '参数'}必须是数字`;
        } else if (min !== undefined && value < min) {
            errorMessage = `${fieldName || '参数'}不能小于${min}`;
        } else if (max !== undefined && value > max) {
            errorMessage = `${fieldName || '参数'}不能大于${max}`;
        }
        
        if (errorMessage) {
            errorElement.textContent = errorMessage;
            errorElement.classList.remove('hidden');
            inputElement.classList.add('border-red-500');
            return false;
        } else {
            errorElement.classList.add('hidden');
            inputElement.classList.remove('border-red-500');
            return true;
        }
    }
    
    // --- 添加表单验证函数 ---
    function validateForm() {
        let isValid = true;
        
        // 验证单次买入金额
        isValid = validateParameter(
            elements.singleBuyAmount, 
            elements.singleBuyAmountError, 
            paramRanges.singleBuyAmount?.min, 
            paramRanges.singleBuyAmount?.max,
            "单次买入金额"
        ) && isValid;
        
        // 验证首次止盈比例
        isValid = validateParameter(
            elements.firstProfitSell, 
            elements.firstProfitSellError, 
            paramRanges.firstProfitSell?.min, 
            paramRanges.firstProfitSell?.max,
            "首次止盈比例"
        ) && isValid;
        
        // 验证首次盈利平仓卖出
        isValid = validateParameter(
            elements.stockGainSellPencent, 
            elements.stockGainSellPencentError, 
            paramRanges.stockGainSellPencent?.min, 
            paramRanges.stockGainSellPencent?.max,
            "首次盈利平仓卖出比例"
        ) && isValid;
        
        // 验证补仓跌幅
        isValid = validateParameter(
            elements.stopLossBuy, 
            elements.stopLossBuyError, 
            paramRanges.stopLossBuy?.min, 
            paramRanges.stopLossBuy?.max,
            "补仓跌幅"
        ) && isValid;
        
        // 验证止损比例
        isValid = validateParameter(
            elements.stockStopLoss, 
            elements.stockStopLossError, 
            paramRanges.stockStopLoss?.min, 
            paramRanges.stockStopLoss?.max,
            "止损比例"
        ) && isValid;
        
        // 验证单只股票最大持仓
        isValid = validateParameter(
            elements.singleStockMaxPosition, 
            elements.singleStockMaxPositionError, 
            paramRanges.singleStockMaxPosition?.min, 
            paramRanges.singleStockMaxPosition?.max,
            "单只股票最大持仓"
        ) && isValid;
        
        // 验证最大总持仓
        isValid = validateParameter(
            elements.totalMaxPosition, 
            elements.totalMaxPositionError, 
            paramRanges.totalMaxPosition?.min, 
            paramRanges.totalMaxPosition?.max,
            "最大总持仓"
        ) && isValid;
        
        return isValid;
    }

    async function syncAutoSwitch(payload, rollback) {
        try {
            const response = await apiRequest(API_ENDPOINTS.saveConfig, {
                method: 'POST',
                body: JSON.stringify(payload)
            });
            if (response.status !== 'success') {
                throw new Error(response.message || '保存自动开关失败');
            }
        } catch (error) {
            rollback();
            showMessage(error.message || '保存自动开关失败', 'error');
            throw error;
        }
    }

    async function setGlobalAutoOperation(newMonitoringState) {
        if (!validateForm()) {
            showMessage("请检查配置参数，修正错误后再启动自动操作", 'error');
            if (elements.globalAutoOperation) {
                elements.globalAutoOperation.checked = isMonitoring;
            }
            return;
        }

        userMonitoringIntent = newMonitoringState;
        const endpoint = newMonitoringState ? API_ENDPOINTS.startMonitor : API_ENDPOINTS.stopMonitor;
        const actionText = newMonitoringState ? '启动' : '停止';
        elements.toggleMonitorBtn.disabled = true;
        if (elements.globalAutoOperation) {
            elements.globalAutoOperation.disabled = true;
        }

        try {
            const data = await apiRequest(endpoint, {
                method: 'POST',
                body: JSON.stringify({ isMonitoring: newMonitoringState })
            });

            if (data.status === 'success') {
                isMonitoring = newMonitoringState;
                updateMonitoringUI();
            } else {
                showMessage(`${actionText}自动操作失败: ${data.message || '未知错误'}`, 'error');
                userMonitoringIntent = null;
                if (elements.globalAutoOperation) {
                    elements.globalAutoOperation.checked = isMonitoring;
                }
            }
        } catch (error) {
            showMessage(`${actionText}自动操作失败: ${error.message}`, 'error');
            userMonitoringIntent = null;
            if (elements.globalAutoOperation) {
                elements.globalAutoOperation.checked = isMonitoring;
            }
        } finally {
            elements.toggleMonitorBtn.disabled = false;
            if (elements.globalAutoOperation) {
                elements.globalAutoOperation.disabled = false;
            }
            setTimeout(() => {
                elements.messageArea.innerHTML = '';
            }, 3000);
        }
    }
    
    // --- 添加参数监听器 ---
    function addParameterValidationListeners() {
        // 为每个需要验证的输入框添加监听器
        elements.singleBuyAmount.addEventListener('change', () => {
            if (validateParameter(
                elements.singleBuyAmount, 
                elements.singleBuyAmountError, 
                paramRanges.singleBuyAmount?.min, 
                paramRanges.singleBuyAmount?.max,
                "单次买入金额"
            )) {
                throttledSyncParameter('singleBuyAmount', parseFloat(elements.singleBuyAmount.value));
            }
        });
        
        elements.firstProfitSell.addEventListener('change', () => {
            if (validateParameter(
                elements.firstProfitSell, 
                elements.firstProfitSellError, 
                paramRanges.firstProfitSell?.min, 
                paramRanges.firstProfitSell?.max,
                "首次止盈比例"
            )) {
                throttledSyncParameter('firstProfitSell', parseFloat(elements.firstProfitSell.value));
            }
        });
        
        elements.stockGainSellPencent.addEventListener('change', () => {
            if (validateParameter(
                elements.stockGainSellPencent, 
                elements.stockGainSellPencentError, 
                paramRanges.stockGainSellPencent?.min, 
                paramRanges.stockGainSellPencent?.max,
                "首次盈利平仓卖出比例"
            )) {
                throttledSyncParameter('stockGainSellPencent', parseFloat(elements.stockGainSellPencent.value));
            }
        });
        
        elements.stopLossBuy.addEventListener('change', () => {
            if (validateParameter(
                elements.stopLossBuy, 
                elements.stopLossBuyError, 
                paramRanges.stopLossBuy?.min, 
                paramRanges.stopLossBuy?.max,
                "补仓跌幅"
            )) {
                throttledSyncParameter('stopLossBuy', parseFloat(elements.stopLossBuy.value));
            }
        });
        
        elements.stockStopLoss.addEventListener('change', () => {
            if (validateParameter(
                elements.stockStopLoss, 
                elements.stockStopLossError, 
                paramRanges.stockStopLoss?.min, 
                paramRanges.stockStopLoss?.max,
                "止损比例"
            )) {
                throttledSyncParameter('stockStopLoss', parseFloat(elements.stockStopLoss.value));
            }
        });
        
        elements.singleStockMaxPosition.addEventListener('change', () => {
            if (validateParameter(
                elements.singleStockMaxPosition, 
                elements.singleStockMaxPositionError, 
                paramRanges.singleStockMaxPosition?.min, 
                paramRanges.singleStockMaxPosition?.max,
                "单只股票最大持仓"
            )) {
                throttledSyncParameter('singleStockMaxPosition', parseFloat(elements.singleStockMaxPosition.value));
            }
        });
        
        elements.totalMaxPosition.addEventListener('change', () => {
            if (validateParameter(
                elements.totalMaxPosition, 
                elements.totalMaxPositionError, 
                paramRanges.totalMaxPosition?.min, 
                paramRanges.totalMaxPosition?.max,
                "最大总持仓"
            )) {
                throttledSyncParameter('totalMaxPosition', parseFloat(elements.totalMaxPosition.value));
            }
        });
        
        // 开关类参数的实时同步
        elements.allowBuy.addEventListener('change', (event) => {
            throttledSyncParameter('allowBuy', event.target.checked);
        });

        elements.allowSell.addEventListener('change', (event) => {
            throttledSyncParameter('allowSell', event.target.checked);
        });

        // 模拟交易模式切换监听
        elements.simulationMode.addEventListener('change', (event) => {
            isSimulationMode = event.target.checked;
            userSimulationModeIntent = event.target.checked;  // 记录用户意图，防 fetchStatus 覆盖
            updateSimulationModeUI();
            throttledSyncParameter('simulationMode', event.target.checked);
        });

        // 自动止盈分开关
        elements.globalAllowBuySell.addEventListener('change', (event) => {
            // 明确：这里只影响非网格自动策略，不影响全局自动操作总开关
            const autoTradingEnabled = event.target.checked;
            isAutoTradingEnabled = autoTradingEnabled; // 更新本地状态
            userAutoTradingIntent = autoTradingEnabled; // 记录用户意图，防 fetchStatus 覆盖

            syncAutoSwitch(
                { globalAllowBuySell: autoTradingEnabled },
                () => {
                    event.target.checked = !autoTradingEnabled;
                    isAutoTradingEnabled = !autoTradingEnabled;
                    userAutoTradingIntent = null;
                }
            )
            .then(response => {
                console.log("允许自动止盈状态已更新:", autoTradingEnabled);
            })
            .catch(error => {
                console.error("更新允许自动止盈状态失败:", error);
            });
        });

        // 自动网格分开关
        elements.globalAllowGridTrading.addEventListener('change', (event) => {
            const gridTradingEnabled = event.target.checked;
            isGridTradingEnabled = gridTradingEnabled;
            userGridTradingIntent = gridTradingEnabled;

            syncAutoSwitch(
                { globalAllowGridTrading: gridTradingEnabled },
                () => {
                    event.target.checked = !gridTradingEnabled;
                    isGridTradingEnabled = !gridTradingEnabled;
                    userGridTradingIntent = null;
                }
            )
            .then(response => {
                console.log("允许自动网格状态已更新:", gridTradingEnabled);
            })
            .catch(error => {
                console.error("更新允许自动网格状态失败:", error);
            });
        });
        
        // 其他开关类参数实时同步
        elements.firstProfitSellEnabled.addEventListener('change', (event) => {
            throttledSyncParameter('firstProfitSellEnabled', event.target.checked);
        });

        elements.firstProfitSellPencent.addEventListener('change', (event) => {
            throttledSyncParameter('firstProfitSellPencent', event.target.checked);
        });

        elements.stopLossBuyEnabled.addEventListener('change', (event) => {
            throttledSyncParameter('stopLossBuyEnabled', event.target.checked);
        });

        elements.StopLossEnabled.addEventListener('change', (event) => {
            throttledSyncParameter('StopLossEnabled', event.target.checked);
        });
        
    }
    
    // 更新模拟交易模式UI
    function updateSimulationModeUI() {
        if (isSimulationMode) {
            elements.simulationModeWarning.classList.remove('hidden');
            elements.executeBuyBtn.classList.add('bg-orange-600', 'hover:bg-orange-700');
            elements.executeBuyBtn.classList.remove('bg-cyan-600', 'hover:bg-cyan-700');
        } else {
            elements.simulationModeWarning.classList.add('hidden');
            elements.executeBuyBtn.classList.remove('bg-orange-600', 'hover:bg-orange-700');
            elements.executeBuyBtn.classList.add('bg-cyan-600', 'hover:bg-cyan-700');
        }
    }
    
    // --- 节流函数 ---
    function throttle(func, limit) {
        let lastFunc;
        let lastRan;
        return function() {
            const context = this;
            const args = arguments;
            if (!lastRan) {
                func.apply(context, args);
                lastRan = Date.now();
            } else {
                clearTimeout(lastFunc);
                lastFunc = setTimeout(function() {
                    if ((Date.now() - lastRan) >= limit) {
                        func.apply(context, args);
                        lastRan = Date.now();
                    }
                }, limit - (Date.now() - lastRan));
            }
        }
    }
    
    // 判断两个数据是否基本相同（避免不必要的UI更新）
    function areDataEqual(oldData, newData, ignoreFields = []) {
        if (!oldData || !newData) return false;
        
        // 对于简单对象，比较关键字段
        for (const key in newData) {
            if (ignoreFields.includes(key)) continue;
            
            if (typeof newData[key] === 'number' && typeof oldData[key] === 'number') {
                // 对于数值，考虑舍入误差
                if (Math.abs(newData[key] - oldData[key]) > 0.001) return false;
            } else if (newData[key] !== oldData[key]) {
                return false;
            }
        }
        
        return true;
    }

    // --- 工具函数 ---
    function showMessage(text, type = 'info', duration = 5000) {
        elements.messageArea.innerHTML = ''; 
        const messageDiv = document.createElement('div');
        messageDiv.textContent = text;
        messageDiv.className = `status-message ${type}`;
        elements.messageArea.appendChild(messageDiv);

        if (duration > 0) {
            setTimeout(() => {
                if (messageDiv.parentNode === elements.messageArea) {
                    elements.messageArea.removeChild(messageDiv);
                }
            }, duration);
        }
    }

    // 显示刷新状态 - 添加节流
    function showRefreshStatus() {
        // 限制刷新状态显示频率 - 最少间隔3秒
        const now = Date.now();
        if (now - lastRefreshStatusShown < 3000) {
            return;
        }
        lastRefreshStatusShown = now;
        
        // 如果已经存在刷新状态元素，则移除它
        const existingStatus = document.getElementById('refreshStatus');
        if (existingStatus) {
            existingStatus.remove();
        }
        
        // 创建新的刷新状态元素
        const statusElement = document.createElement('div');
        statusElement.id = 'refreshStatus';
        statusElement.className = 'fixed bottom-2 right-2 bg-blue-100 text-blue-800 px-2 py-1 rounded text-xs';
        statusElement.innerHTML = '数据刷新中...';
        document.body.appendChild(statusElement);
        
        // 0.5秒后淡出
        setTimeout(() => {
            statusElement.style.animation = 'fadeOut 0.5s ease-in-out';
            setTimeout(() => {
                if (statusElement.parentNode) {
                    statusElement.parentNode.removeChild(statusElement);
                }
            }, 500);
        }, 500);
    }

    // 显示更新指示器
    function showUpdatedIndicator() {
        // 检查最近是否已经显示过更新指示器
        const now = Date.now();
        if (now - lastRefreshStatusShown < 2000) {
            return; // 如果2秒内已显示过刷新状态，则不显示更新指示器
        }
        
        const indicator = document.createElement('div');
        indicator.className = 'fixed top-2 left-2 bg-green-100 text-green-800 px-2 py-1 rounded text-xs z-50';
        indicator.textContent = '数据已更新';
        document.body.appendChild(indicator);
        
        setTimeout(() => {
            indicator.style.opacity = '0';
            indicator.style.transition = 'opacity 0.5s';
            setTimeout(() => {
                if (indicator.parentNode) {
                    indicator.parentNode.removeChild(indicator);
                }
            }, 500);
        }, 1000);
    }

    // API 基础 URL 始终指向当前页面的 origin（多账号下每个端口独立访问）
    function _buildApiEndpoints() {
        API_BASE_URL = window.location.origin;
        API_ENDPOINTS = {};
        for (let key in ORIGINAL_API_ENDPOINTS) {
            API_ENDPOINTS[key] = `${API_BASE_URL}${ORIGINAL_API_ENDPOINTS[key]}`;
        }
    }

    function getApiTokenHeader() {
        let token = elements.apiToken ? elements.apiToken.value.trim() : '';
        if (!token) {
            token = (localStorage.getItem('qmt_api_token') || '').trim();
        }
        return token ? { 'X-API-Token': token } : {};
    }

    async function apiFetch(url, options = {}) {
        const headers = {
            'Accept': 'application/json',
            ...getApiTokenHeader(),
            ...(options.headers || {}),
        };
        if (options.body && !headers['Content-Type']) {
            headers['Content-Type'] = 'application/json';
        }

        return fetch(url, {
            ...options,
            headers,
        });
    }

    // API请求函数 - 添加节流
    async function apiRequest(url, options = {}) {
        // 提取URL中的关键部分用于日志
        const urlParts = url.split('/');
        const endpoint = urlParts[urlParts.length - 1].split('?')[0]; // 获取API路径的最后一部分

        console.log(`API Request: ${options.method || 'GET'} ${endpoint}`, options.body ? JSON.parse(options.body) : '');
        try {
            const response = await apiFetch(url, options);

            if (!response.ok) {
                let errorMsg = `HTTP error! Status: ${response.status}`;
                try {
                    const errData = await response.json();
                    errorMsg += ` - ${errData.message || JSON.stringify(errData)}`;
                    
                    // 处理参数验证错误
                    if (errData.errors && Array.isArray(errData.errors)) {
                        errorMsg += `\n参数错误: ${errData.errors.join(', ')}`;
                    }
                } catch (e) { /* 忽略非JSON响应错误 */ }
                throw new Error(errorMsg);
            }

            const data = await response.json();
            console.log(`API Response: ${options.method || 'GET'} ${endpoint}`, data.status || 'success');

            // 注意: 不在此处调用 updateConnectionStatus(true)
            // 连接状态由专用轮询函数 throttledCheckApiConnection (每5秒) 统一维护，
            // 避免任意 API 调用成功时误将 QMT 断连状态覆盖为"已连接"。

            return data;
        } catch (error) {
            console.error(`API Error: ${options.method || 'GET'} ${endpoint}`, error);
            showMessage(`请求失败: ${error.message}`, 'error');

            // 仅在网络级别错误（服务器完全不可达）时标记断连，
            // HTTP 4xx/5xx 应用层错误不代表 QMT 连接问题。
            if (endpoint !== 'connection/status' && error instanceof TypeError) {
                updateConnectionStatus(false);
            }

            throw error;
        }
    }

    // --- UI更新函数 ---
    function updateConfigForm(config) {
        console.log("Updating config form:", config);
        if (!config) return;
        elements.singleBuyAmount.value = config.singleBuyAmount ?? '35000';
        elements.firstProfitSell.value = config.firstProfitSell ? parseFloat(config.firstProfitSell).toFixed(2) : '5.00';
        elements.firstProfitSellEnabled.checked = config.firstProfitSellEnabled ?? true;
        elements.stockGainSellPencent.value = config.stockGainSellPencent ?? '60.00';
        elements.firstProfitSellPencent.checked = config.firstProfitSellPencent ?? true;
        elements.allowBuy.checked = config.allowBuy ?? true;
        elements.allowSell.checked = config.allowSell ?? true;
        elements.stopLossBuy.value = config.stopLossBuy ? parseFloat(config.stopLossBuy).toFixed(2) : '5.00';
        elements.stopLossBuyEnabled.checked = config.stopLossBuyEnabled ?? true;
        elements.stockStopLoss.value = config.stockStopLoss ? parseFloat(config.stockStopLoss).toFixed(2) : '7.00';
        elements.StopLossEnabled.checked = config.StopLossEnabled ?? true;
        elements.singleStockMaxPosition.value = config.singleStockMaxPosition ?? '70000';
        elements.totalMaxPosition.value = config.totalMaxPosition ?? '400000';
        elements.globalAllowBuySell.checked = config.globalAllowBuySell ?? true;
        elements.globalAllowGridTrading.checked = config.globalAllowGridTrading ?? true;
        elements.simulationMode.checked = config.simulationMode ?? false;

        isMonitoring = config.globalAutoOperation ?? false;
        isAutoTradingEnabled = config.globalAllowBuySell ?? false;
        isGridTradingEnabled = config.globalAllowGridTrading ?? true;

        // 更新模拟交易模式状态
        isSimulationMode = config.simulationMode ?? false;
        updateSimulationModeUI();
    }

    function updateAccountValuation(valuation, brokerValue, totalAssets) {
        const validAsset = Number.isFinite(Number(totalAssets)) && Number(totalAssets) > 0;
        const quote = valuation?.quote_market_value;
        const useQuote = valuation && valuation.status !== 'unavailable'
            && typeof quote === 'number' && Number.isFinite(quote) && quote >= 0;
        const value = useQuote ? quote : Number(brokerValue);
        elements.maxHoldingValue.textContent = validAsset && Number.isFinite(value) ? value.toFixed(2) : '--';
        const label = document.getElementById('accountMarketValueLabel');
        if (label) label.textContent = useQuote ? (valuation.status === 'static' ? '静态估值' : '行情估值') : '柜台市值';
        const detail = [valuation?.reason, '柜台市值: ' + brokerValue,
            valuation?.quote_asof ? '行情时间: ' + valuation.quote_asof : '',
            valuation?.asset_asof ? '资金取数时间: ' + valuation.asset_asof : ''].filter(Boolean).join('；');
        elements.maxHoldingValue.title = validAsset ? detail : '账户信息待更新';
        const hint = document.getElementById('accountValuationHint');
        if (hint) {
            const diff = valuation?.broker_identity_diff;
            hint.textContent = validAsset && typeof diff === 'number' && diff !== 0
                ? '原始资产差额 ' + diff.toFixed(2) + ' 元' : '';
            hint.title = detail;
        }
    }

    // 修改后的updateStatusDisplay函数 - 关键修改在这里
    function updateStatusDisplay(statusData) {
        // 检查数据是否实际变化
        const lastStatusData = window._lastStatusData || {};
        const isDataChanged = !areDataEqual(lastStatusData, statusData, ['timestamp']);
        
        if (!isDataChanged && window._lastStatusData) {
            console.log("Status data unchanged, skipping update");
            return;
        }
        
        window._lastStatusData = {...statusData};
        console.log("Updating status display - data changed");
    
        if (!statusData) return;
    
        // 账户信息更新
        elements.accountId.textContent = statusData.account?.id ?? '--';
        const validAsset = Number.isFinite(statusData.account?.totalAssets) && statusData.account.totalAssets > 0;
        elements.availableBalance.textContent = validAsset ? statusData.account.availableBalance.toFixed(2) : '--';
        elements.totalAssets.textContent = validAsset ? statusData.account.totalAssets.toFixed(2) : '--';
        updateAccountValuation(statusData.account?.valuation, statusData.account?.maxHoldingValue, statusData.account?.totalAssets);
        const validation = statusData.account?.openValidation;
        const validationNames = {valid: '开盘财务核对通过', pending_review: '开盘财务差额待复核',
            unverified: '开盘财务尚未核验', unavailable: '暂无开盘财务证据'};
        elements.lastUpdateTimestamp.title = validationNames[validation?.status] || '';
        const hint = document.getElementById('accountValuationHint');
        if (hint && validation?.status === 'pending_review') {
            hint.textContent += (hint.textContent ? '；' : '') + '开盘差额待复核 ' + validation.identity_diff + ' 元';
        }
        if (hint && statusData.account?.quoteMode === 'reference') {
            hint.textContent += (hint.textContent ? '；' : '') + '非连续交易时段，行情仅供参考';
        }
        const accountState = statusData.account?.dataStatus;
        const accountTime = statusData.account?.timestamp ?? '--';
        elements.lastUpdateTimestamp.textContent = accountTime
            + (accountState === 'stale' ? '（缓存已过期，等待账户更新）'
                : accountState === 'unavailable' ? '（账户数据不可用）' : '');
        
        // 获取后端状态，三个自动开关都按“用户意图优先，否则以后端为准”同步
        const backendMonitoring = statusData.settings?.isMonitoring ?? statusData.isMonitoring ?? false;
        const backendAutoTrading = statusData.settings?.enableAutoTrading ?? false;
        const backendGridTrading = statusData.settings?.enableGridTrading ?? true;
    
        // 更新自动交易状态 - 用户意图优先，防 fetchStatus 覆盖用户操作
        if (userAutoTradingIntent !== null) {
            isAutoTradingEnabled = userAutoTradingIntent;
            elements.globalAllowBuySell.checked = userAutoTradingIntent;
            userAutoTradingIntent = null;
        } else {
            isAutoTradingEnabled = backendAutoTrading;
            elements.globalAllowBuySell.checked = isAutoTradingEnabled;
        }

        if (userGridTradingIntent !== null) {
            isGridTradingEnabled = userGridTradingIntent;
            elements.globalAllowGridTrading.checked = userGridTradingIntent;
            userGridTradingIntent = null;
        } else {
            isGridTradingEnabled = backendGridTrading;
            elements.globalAllowGridTrading.checked = isGridTradingEnabled;
        }
        
        syncMonitoringState(backendMonitoring, 'status');
        
        // 更新系统设置
        if (statusData.settings) {
            // 同步模拟交易模式状态 - 用户意图优先，防 fetchStatus 覆盖用户操作
            if (userSimulationModeIntent !== null) {
                isSimulationMode = userSimulationModeIntent;
                elements.simulationMode.checked = userSimulationModeIntent;
                userSimulationModeIntent = null;
            } else {
                isSimulationMode = statusData.settings.simulationMode || false;
                elements.simulationMode.checked = isSimulationMode;
            }

            // 同步允许买卖设置
            elements.allowBuy.checked = statusData.settings.allowBuy || false;
            elements.allowSell.checked = statusData.settings.allowSell || false;

            // 更新模拟交易模式UI
            updateSimulationModeUI();
        }
    }

    // 全局自动操作总开关 UI 更新函数，与非网格策略自动状态分离
    function updateMonitoringUI() {
        if (elements.globalAutoOperation) {
            elements.globalAutoOperation.checked = isMonitoring;
        }

        if (isMonitoring) {
            elements.statusIndicator.textContent = '运行中';
            elements.statusIndicator.className = 'text-lg font-bold text-green-600';
            elements.toggleMonitorBtn.textContent = '停止自动操作';
            elements.toggleMonitorBtn.classList.remove('bg-blue-600', 'hover:bg-blue-700');
            elements.toggleMonitorBtn.classList.add('bg-red-600', 'hover:bg-red-700');
            
            // 只有在非轮询状态下才开始轮询
            if (!pollingIntervalId) {
                startPolling();
            }
        } else {
            elements.statusIndicator.textContent = '未运行';
            elements.statusIndicator.className = 'text-lg font-bold text-red-600';
            elements.toggleMonitorBtn.textContent = '开始自动操作';
            elements.toggleMonitorBtn.classList.remove('bg-red-600', 'hover:bg-red-700');
            elements.toggleMonitorBtn.classList.add('bg-blue-600', 'hover:bg-blue-700');
            
            // 只有在轮询状态下才停止轮询
            if (pollingIntervalId) {
                stopPolling();
            }
        }
    }

    function syncMonitoringState(backendMonitoring, source) {
        if (backendMonitoring === undefined || backendMonitoring === null) return;

        if (userMonitoringIntent !== null) {
            console.log(`使用用户意图设置自动操作总开关: ${userMonitoringIntent} (${source})`);
            isMonitoring = userMonitoringIntent;
            userMonitoringIntent = null;
        } else {
            isMonitoring = !!backendMonitoring;
        }

        updateMonitoringUI();
    }

    // 轻量级账户信息更新，用于SSE
    function updateQuickAccountInfo(accountInfo) {
        if (accountInfo.data_status) {
            elements.lastUpdateTimestamp.textContent = (accountInfo.timestamp ?? '--')
                + (accountInfo.data_status === 'stale' ? '（缓存已过期，等待账户更新）'
                    : accountInfo.data_status === 'unavailable' ? '（账户数据不可用）' : '');
        }
        const validAsset = Number(accountInfo.total_asset) > 0;
        if (accountInfo.available !== undefined) {
            elements.availableBalance.textContent = validAsset ? parseFloat(accountInfo.available).toFixed(2) : '--';
            // 添加闪烁效果
            elements.availableBalance.classList.add('highlight-update');
            setTimeout(() => {
                elements.availableBalance.classList.remove('highlight-update');
            }, 1000);
        }

        if (accountInfo.market_value !== undefined) {
            updateAccountValuation(accountInfo.valuation, accountInfo.market_value, accountInfo.total_asset);
            elements.maxHoldingValue.classList.add('highlight-update');
            setTimeout(() => {
                elements.maxHoldingValue.classList.remove('highlight-update');
            }, 1000);
        }

        if (accountInfo.total_asset !== undefined) {
            elements.totalAssets.textContent = validAsset ? parseFloat(accountInfo.total_asset).toFixed(2) : '--';
            elements.totalAssets.classList.add('highlight-update');
            setTimeout(() => {
                elements.totalAssets.classList.remove('highlight-update');
            }, 1000);
        }
    }

    // 更新自动操作状态，用于 SSE；总开关和两个分开关都以后端运行态定期同步
    function updateMonitoringInfo(monitoringInfo) {
        if (!monitoringInfo) return;

        if (monitoringInfo.isMonitoring !== undefined) {
            syncMonitoringState(monitoringInfo.isMonitoring, 'sse');
        }

        // 用户意图优先：SSE 推送也不能覆盖用户正在进行的切换操作
        if (monitoringInfo.autoTradingEnabled !== undefined) {
            if (userAutoTradingIntent !== null) {
                isAutoTradingEnabled = userAutoTradingIntent;
                elements.globalAllowBuySell.checked = userAutoTradingIntent;
                userAutoTradingIntent = null;
            } else {
                isAutoTradingEnabled = monitoringInfo.autoTradingEnabled;
                elements.globalAllowBuySell.checked = isAutoTradingEnabled;
            }
        }

        if (monitoringInfo.gridTradingEnabled !== undefined) {
            if (userGridTradingIntent !== null) {
                isGridTradingEnabled = userGridTradingIntent;
                elements.globalAllowGridTrading.checked = userGridTradingIntent;
                userGridTradingIntent = null;
            } else {
                isGridTradingEnabled = monitoringInfo.gridTradingEnabled;
                elements.globalAllowGridTrading.checked = isGridTradingEnabled;
            }
        }

        // 更新允许买入/卖出状态
        if (monitoringInfo.allowBuy !== undefined) {
            elements.allowBuy.checked = monitoringInfo.allowBuy;
        }

        if (monitoringInfo.allowSell !== undefined) {
            elements.allowSell.checked = monitoringInfo.allowSell;
        }

        // 更新模拟交易模式 (SSE) - 用户意图优先
        if (monitoringInfo.simulationMode !== undefined) {
            const wasSimulationMode = isSimulationMode;  // 先捕获旧值再修改，否则下方比较会 ReferenceError
            if (userSimulationModeIntent !== null) {
                isSimulationMode = userSimulationModeIntent;
                elements.simulationMode.checked = userSimulationModeIntent;
                userSimulationModeIntent = null;
            } else {
                isSimulationMode = monitoringInfo.simulationMode;
                elements.simulationMode.checked = isSimulationMode;
            }

            // 只有状态有变化时才更新UI
            if (wasSimulationMode !== isSimulationMode) {
                updateSimulationModeUI();
            }
        }
    }

    // 显示股票选择对话框
    function showStockSelectDialog(title, content, confirmCallback) {
        const dialog = document.getElementById('stockSelectDialog');
        const dialogTitle = document.getElementById('dialogTitle');
        const dialogContent = document.getElementById('dialogContent');
        const dialogConfirmBtn = document.getElementById('dialogConfirmBtn');
        const dialogCancelBtn = document.getElementById('dialogCancelBtn');
        
        // 设置对话框标题和内容
        dialogTitle.textContent = title;
        dialogContent.innerHTML = content;
        
        // 设置确认按钮事件
        dialogConfirmBtn.onclick = () => {
            confirmCallback();
            dialog.classList.add('hidden');
        };
        
        // 设置取消按钮事件
        dialogCancelBtn.onclick = () => {
            dialog.classList.add('hidden');
        };
        
        // 显示对话框
        dialog.classList.remove('hidden');
    }

    // 处理从备选池随机买入（修改为可编辑版本）
    async function handleRandomPoolBuy(quantity) {
        try {
            // 从后端获取备选池股票列表
            const response = await apiRequest(API_ENDPOINTS.getStockPool);
            
            if (response.status === 'success' && Array.isArray(response.data)) {
                const stocks = response.data;
                
                // 构建对话框内容 - 使用可编辑的文本框而非只读显示
                // 转义防止 stock_code 含 </textarea><script> 时逃逸 textarea 执行脚本
                const content = `
                    <p class="mb-2">以下股票将被用于随机买入（可编辑）：</p>
                    <textarea id="randomPoolStockInput" class="w-full border rounded p-2 h-40">${escapeHtml(stocks.join('\n'))}</textarea>
                `;
                
                // 显示对话框
                showStockSelectDialog(
                    '确认随机买入股票',
                    content,
                    () => {
                        // 获取用户可能编辑过的股票代码
                        const input = document.getElementById('randomPoolStockInput').value;
                        const editedStocks = input.split('\n')
                            .map(s => s.trim())
                            .filter(s => s.length > 0);
                        
                        if (editedStocks.length === 0) {
                            showMessage('请输入有效的股票代码', 'warning');
                            return;
                        }
                        
                        // 确认后执行买入，使用编辑后的股票列表
                        executeBuyAction('random_pool', quantity, editedStocks);
                    }
                );
            } else {
                throw new Error(response.message || '获取备选池股票失败');
            }
        } catch (error) {
            showMessage(`获取备选池股票失败: ${error.message}`, 'error');
        }
    }

    // 处理自定义股票买入
    function handleCustomStockBuy(quantity) {
        // 构建对话框内容
        const content = `
            <p class="mb-2">请输入要买入的股票代码（一行一个）：</p>
            <textarea id="customStockInput" class="w-full border rounded p-2" style="height:110px"></textarea>
            <div class="mt-2 flex gap-2">
                <button type="button" onclick="previewStockNames()" class="px-3 py-1 text-xs bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100">预览名称</button>
            </div>
            <div id="stockPreviewArea" class="mt-2 hidden">
                <div id="stockPreviewList" class="border rounded bg-gray-50 p-2 max-h-40 overflow-y-auto text-sm space-y-1"></div>
            </div>
        `;
        
        // 显示对话框
        showStockSelectDialog(
            '自定义股票买入',
            content,
            () => {
                // 获取用户输入的股票代码
                const input = document.getElementById('customStockInput').value;
                const stocks = input.split('\n')
                    .map(s => s.trim())
                    .filter(s => s.length > 0);
                
                if (stocks.length === 0) {
                    showMessage('请输入有效的股票代码', 'warning');
                    return;
                }
                
                // 执行买入
                executeBuyAction('custom_stock', quantity, stocks);
            }
        );
    }

    // 执行买入动作
    async function executeBuyAction(strategy, quantity, stocks) {
        elements.executeBuyBtn.disabled = true;
        showMessage(`执行买入 (${strategy}, ${quantity}只)...`, 'loading', 0);
        
        try {
            const buyData = {
                strategy: strategy,
                quantity: quantity,
                stocks: stocks,
                ...getConfigData() // 包含所有配置参数
            };
            
            const data = await apiRequest(API_ENDPOINTS.executeBuy, {
                method: 'POST',
                body: JSON.stringify(buyData),
            });
            
            if (data.status === 'success') {
                showMessage(data.message || "买入指令已发送", 'success');
                
                // 重置请求锁定状态
                requestLocks.holdings = false;
                requestLocks.logs = false;
                currentHoldingsVersion = 0; // 重置版本号，强制刷新
                
                // 刷新相关数据
                await fetchHoldings();
                await fetchLogs();
                await fetchStatus(); // 更新余额等
            } else {
                showMessage(data.message || "买入指令发送失败", 'error');
            }
        } catch (error) {
            // 错误已由apiRequest处理
        } finally {
            elements.executeBuyBtn.disabled = false;
            // 3秒后清除消息
            setTimeout(() => {
                elements.messageArea.innerHTML = '';
            }, 3000);
        }
    }

    // 判断持仓数据是否需要更新
    function shouldUpdateRow(oldData, newData) {
        // 检查关键字段是否有变化
        const keysToCheck = ['current_price', 'market_value', 'profit_ratio', 'available', 'volume', 'change_percentage', 'base_cost_price', 'stop_profit_enabled', 'unavailable_volume', 'restriction_reason', 'restriction_detail', 'position_asof'];
        return keysToCheck.some(key => {
            // 对于数值，考虑舍入误差
            if (typeof oldData[key] === 'number' && typeof newData[key] === 'number') {
                return Math.abs(oldData[key] - newData[key]) > 0.001;
            }
            return oldData[key] !== newData[key];
        });
    }

    function formatBaseCostPrice(stock) {
        const value = Number(stock && stock.base_cost_price);
        return Number.isFinite(value) && value > 0 ? value.toFixed(2) : '--';
    }

    // 更新现有持仓行（仅更新持仓数据，不更新checkbox状态）
    function updateExistingRow(row, stock) {
        // 更新各个单元格的值
        const cells = row.querySelectorAll('td');
        const normalizedCode = normalizeStockCode(stock.stock_code);

        // ⭐ 使用后端返回的grid_session_active字段来判断是否有活跃的网格会话
        const hasActiveGrid = stock.grid_session_active === true;

        // 更新行的边框样式（视觉指示，不影响checkbox状态）
        row.className = hasActiveGrid
            ? 'hover:bg-gray-50 even:bg-gray-100 border-l-4 border-l-green-500'
            : 'hover:bg-gray-50 even:bg-gray-100';

        // ⭐ checkbox状态由 updateAllGridTradingStatus 独立管理，此处不更新

        // 更新基本信息
        if (normalizedCode) {
            row.dataset.stockCode = normalizedCode;
        }
        cells[1].textContent = normalizedCode || '--';
        cells[2].textContent = stock.stock_name || stock.name || '--';

        // 更新涨跌幅，包括类名
        const changePercentage = parseFloat(stock.change_percentage || 0);
        cells[3].textContent = `${changePercentage.toFixed(2)}%`;
        cells[3].className = `border p-2 ${changePercentage >= 0 ? 'text-red-600' : 'text-green-600'}`;

        // 更新价格、成本和盈亏
        cells[4].textContent = parseFloat(stock.current_price || 0).toFixed(2);
        cells[5].textContent = parseFloat(stock.cost_price || 0).toFixed(2);

        const profitRatio = parseFloat(stock.profit_ratio || 0);
        cells[6].textContent = `${profitRatio.toFixed(2)}%`;
        cells[6].className = `border p-2 ${profitRatio >= 0 ? 'text-red-600' : 'text-green-600'}`;

        // 更新持仓信息
        cells[7].textContent = parseFloat(stock.market_value || 0).toFixed(0);
        cells[8].innerHTML = formatAvailability(stock);
        cells[9].textContent = parseFloat(stock.volume || 0).toFixed(0);

        // 更新止盈标志
        cells[10].innerHTML = `<input type="checkbox" ${stock.profit_triggered ? 'checked' : ''} disabled>`;

        // 更新其他数据
        cells[11].textContent = parseFloat(stock.highest_price || 0).toFixed(2);
        cells[12].textContent = parseFloat(stock.stop_loss_price || 0).toFixed(2);
        cells[13].textContent = (stock.open_date || '').split(' ')[0];
        cells[14].textContent = formatBaseCostPrice(stock);

        // 更新动态止盈止损开关（仅同步 checked，保留 createStockRow 绑定的 change 监听）
        const spInput = cells[15] && cells[15].querySelector('.stop-profit-toggle');
        if (spInput) {
            const spEnabled = isStopProfitEnabled(stock);
            if (spInput.checked !== spEnabled) {
                spInput.checked = spEnabled;
            }
        }

        // 高亮闪烁更新的单元格
        cells[4].classList.add('highlight-update');
        setTimeout(() => {
            cells[4].classList.remove('highlight-update');
        }, 1000);
    }

    // 创建新的持仓行（仅创建DOM结构，不设置checkbox状态）
    function formatAvailability(stock) {
        const available = stock.available == null ? '--' : Number(stock.available).toFixed(0);
        const unavailable = stock.unavailable_volume == null ? '--' : Number(stock.unavailable_volume).toFixed(0);
        const detail = escapeHtml(stock.restriction_detail || '原因待确认');
        const asof = escapeHtml(stock.position_asof || '待确认');
        return `<span title="不可卖 ${unavailable} · ${detail}&#10;持仓核对时间：${asof}">${available}</span>`;
    }

    function createStockRow(stock) {
        const row = document.createElement('tr');
        const normalizedCode = normalizeStockCode(stock.stock_code);
        // 股票代码只允许 6 位数字；畸形输入降级为占位 '------'。
        // safeCode 用于所有内联事件 / data 属性 / 显示列——纯数字不可能注入，
        // 规避了 HTML 属性 + JS 字符串双重上下文转义的坑。
        const safeCode = /^\d{6}$/.test(normalizedCode) ? normalizedCode : '------';
        // ⭐ 使用后端返回的grid_session_active字段来判断是否有活跃的网格会话
        const hasActiveGrid = stock.grid_session_active === true;
        // 如果有活跃网格，添加绿色边框（视觉指示）
        row.className = hasActiveGrid
            ? 'hover:bg-gray-50 even:bg-gray-100 border-l-4 border-l-green-500'
            : 'hover:bg-gray-50 even:bg-gray-100';
        row.dataset.stockCode = safeCode; // 添加标识属性

        // 计算关键值
        const changePercentage = parseFloat(stock.change_percentage || 0);
        const profitRatio = parseFloat(stock.profit_ratio || 0);
        const stockName = escapeHtml(stock.stock_name || stock.name || '--');
        const openDate = escapeHtml((stock.open_date || '').split(' ')[0]);

        // ⭐ checkbox根据后端返回的grid_session_active字段设置初始状态
        // 后续的状态更新仍由 updateAllGridTradingStatus 独立管理
        // 构建行内容
        row.innerHTML = `
            <td class="border p-2 text-center">
                <input type="checkbox" class="holding-checkbox"
                       data-id="${safeCode}"
                       data-stock-code="${safeCode}"
                       ${hasActiveGrid ? 'checked' : ''}
                       onmouseenter="showGridTooltip(event, '${safeCode}')"
                       onmouseleave="hideGridTooltip()">
            </td>
            <td class="border p-2">${safeCode}</td>
            <td class="border p-2 cursor-help" onmouseenter="showAdviceTooltip(event, '${safeCode}')" onmouseleave="hideAdviceTooltip()">${stockName}</td>
            <td class="border p-2 ${changePercentage >= 0 ? 'text-red-600' : 'text-green-600'}">${changePercentage.toFixed(2)}%</td>
            <td class="border p-2">${parseFloat(stock.current_price || 0).toFixed(2)}</td>
            <td class="border p-2">${parseFloat(stock.cost_price || 0).toFixed(2)}</td>
            <td class="border p-2 ${profitRatio >= 0 ? 'text-red-600' : 'text-green-600'}">${profitRatio.toFixed(2)}%</td>
            <td class="border p-2">${parseFloat(stock.market_value || 0).toFixed(0)}</td>
            <td class="border p-2">${formatAvailability(stock)}</td>
            <td class="border p-2">${parseFloat(stock.volume || 0).toFixed(0)}</td>
            <td class="border p-2 text-center"><input type="checkbox" ${stock.profit_triggered ? 'checked' : ''} disabled></td>
            <td class="border p-2">${parseFloat(stock.highest_price || 0).toFixed(2)}</td>
            <td class="border p-2">${parseFloat(stock.stop_loss_price || 0).toFixed(2)}</td>
            <td class="border p-2 whitespace-nowrap">${openDate}</td>
            <td class="border p-2">${formatBaseCostPrice(stock)}</td>
            <td class="border p-2 text-center">
                <label class="sp-switch" title="动态止盈止损">
                    <input type="checkbox" class="stop-profit-toggle" ${isStopProfitEnabled(stock) ? 'checked' : ''}>
                    <span class="sp-slider"></span>
                </label>
            </td>
        `;

        // ⭐ checkbox状态由 updateAllGridTradingStatus 独立管理
        // 点击后立即恢复状态，防止浏览器默认行为导致的状态切换

        // 添加点击事件监听器（用于打开网格配置对话框）
        const checkbox = row.querySelector('.holding-checkbox');
        if (checkbox) {
            checkbox.addEventListener('click', async (event) => {
                event.preventDefault(); // 阻止默认的checkbox切换行为

                // ⭐ 立即恢复checkbox的正确状态（防止浏览器切换）
                checkbox.checked = hasActiveGrid;

                await showGridConfigDialog(normalizedCode);
            });
        }

        // 个股「动态止盈止损」拨动开关：change 时调用后端，失败回滚
        const spToggle = row.querySelector('.stop-profit-toggle');
        if (spToggle) {
            spToggle.addEventListener('change', async () => {
                const desired = spToggle.checked;
                spToggle.disabled = true;
                try {
                    await setStopProfitEnabled(normalizedCode, desired);
                    showMessage(`${normalizedCode} 动态止盈止损已${desired ? '开启' : '关闭'}`, 'success');
                } catch (e) {
                    spToggle.checked = !desired; // 回滚
                    showMessage(e.message || '设置动态止盈止损失败', 'error');
                } finally {
                    spToggle.disabled = false;
                }
            });
        }

        return row;
    }

    // 更新持仓表格（增量更新版本）
    function updateHoldingsTable(holdings) {
        // 检查数据是否实际发生变化
        const holdingsStr = JSON.stringify(holdings);
        const hasStaleEmptyRow = Array.isArray(holdings)
            && holdings.length > 0
            && elements.holdingsTableBody.querySelector('tr:not([data-stock-code])');
        if (window._lastHoldingsStr === holdingsStr && !hasStaleEmptyRow) {
            console.log("Holdings data unchanged, skipping update");
            return;
        }
        window._lastHoldingsStr = holdingsStr;

        console.log("Updating holdings table - data changed");
        elements.holdingsLoading.classList.add('hidden');
        elements.holdingsError.classList.add('hidden');

        if (!Array.isArray(holdings) || holdings.length === 0) {
            elements.holdingsTableBody.innerHTML = '<tr data-empty-row="true"><td colspan="16" class="text-center p-4 text-gray-500">无持仓数据</td></tr>';
            return;
        }

        // 从空仓切换到有仓时，先清理空状态占位行，避免“无持仓数据”和真实持仓同时显示。
        elements.holdingsTableBody.querySelectorAll('tr:not([data-stock-code])').forEach(row => row.remove());

        // 获取现有行
        const existingRows = {};
        const existingRowElements = elements.holdingsTableBody.querySelectorAll('tr[data-stock-code]');
        existingRowElements.forEach(row => {
            existingRows[row.dataset.stockCode] = row;
        });

        // 临时文档片段，减少DOM重绘
        const fragment = document.createDocumentFragment();

        // 记录处理过的股票代码
        const processedStocks = new Set();

        // 数据变化标记
        let hasChanges = false;

        holdings.forEach(stock => {
            const stockCode = normalizeStockCode(stock.stock_code);
            if (!stockCode) return;
            processedStocks.add(stockCode);
            
            // 检查是否已存在此股票行
            if (existingRows[stockCode]) {
                // 获取现有数据
                const oldData = existingRows[stockCode].data || {};
                
                // 检查是否需要更新
                if (shouldUpdateRow(oldData, stock)) {
                    updateExistingRow(existingRows[stockCode], stock);
                    hasChanges = true;
                }
                
                // 更新存储的数据
                existingRows[stockCode].data = {...stock};
            } else {
                // 创建新行
                const row = createStockRow(stock);
                // 存储数据引用
                row.data = {...stock};
                fragment.appendChild(row);
                hasChanges = true;
            }
        });

        // 添加新行
        if (fragment.childNodes.length > 0) {
            elements.holdingsTableBody.appendChild(fragment);
        }

        // 移除不再存在的行
        let hasRemovals = false;
        existingRowElements.forEach(row => {
            if (!processedStocks.has(row.dataset.stockCode)) {
                row.remove();
                hasRemovals = true;
            }
        });

        // 只有发生变化时才添加复选框监听器
        if (hasChanges || hasRemovals) {
            addHoldingCheckboxListeners();
        }

        // 基于holdings数据同步网格状态（避免额外请求）
        syncGridStatusFromHoldings(holdings);
    }

    // 基于后端返回的grid_session_active同步网格状态
    function syncGridStatusFromHoldings(holdings) {
        if (!Array.isArray(holdings)) return;

        holdings.forEach(stock => {
            const stockCode = normalizeStockCode(stock.stock_code);
            if (!stockCode) return;

            const hasActiveGrid = stock.grid_session_active === true;
            if (hasActiveGrid) {
                const previous = gridTradingStatus[stockCode] || {};
                gridTradingStatus[stockCode] = {
                    ...previous,
                    status: 'active',
                    lastUpdate: Date.now()
                };
                updateGridCheckboxStyle(stockCode, 'active');
            } else {
                // 仅在原状态为active时清理，避免覆盖paused/stopped
                if (gridTradingStatus[stockCode]?.status === 'active') {
                    delete gridTradingStatus[stockCode];
                    updateGridCheckboxStyle(stockCode, 'none');
                }
            }
        });
    }

    function addHoldingCheckboxListeners() {
        const checkboxes = elements.holdingsTableBody.querySelectorAll('.holding-checkbox');
        checkboxes.forEach(checkbox => {
            // ⭐ checkbox状态由 updateAllGridTradingStatus 独立管理
            // 此处只添加点击事件监听器，用于打开网格配置对话框

            // 检查是否已有监听器（避免重复添加）
            if (!checkbox.dataset.hasClickListener) {
                checkbox.addEventListener('click', async (e) => {
                    e.preventDefault(); // 阻止默认的checkbox切换行为
                    const stockCode = normalizeStockCode(e.target.dataset.stockCode);

                    // ⭐ 立即恢复checkbox的正确状态（防止浏览器切换）
                    const hasActiveGrid = gridTradingStatus[stockCode]?.status === 'active';
                    e.target.checked = hasActiveGrid;

                    // 弹出配置对话框
                    // 如果有active session，对话框会显示当前配置和"停止"按钮
                    // 如果没有active session，对话框会显示默认配置和"启动"按钮
                    await showGridConfigDialog(stockCode);
                });
                checkbox.dataset.hasClickListener = 'true';
            }
        });
    }

    // 策略标识 → 友好中文标签
    const LOG_STRATEGY_LABELS = {
        simu: '模拟',
        auto_partial: '浮盈',
        auto_full: '止盈',
        stop_loss: '止损',
        grid: '网格',
        manual: '手动',
        M_real: '手买',
        M_simu: '模买',
        manual_real: '手卖',
        manual_simu: '模卖',
        external: '外部',
        default: '默认',
        sector_pullback: '尾盘',
        autobuy: '自动买入',
        reorder_take_profit_half: '浮盈',
        reorder_take_profit_full: '止盈',
        reorder_stop_loss: '止损'
    };

    // 复用顶部已提升的 escapeHtml，避免两份实现各自演进。
    function escapeLogHtml(value) {
        return escapeHtml(value);
    }

    function getLogStrategyClass(strategyLabel) {
        if (strategyLabel === '浮盈' || strategyLabel === '止盈') return 'profit-action';
        if (strategyLabel === '止损') return 'stop-loss-action';
        return '';
    }

    // 将 YYYY-MM-DD 转为 今天 / 昨天 / MM-DD
    function formatLogDayLabel(dayStr) {
        const today = new Date();
        const fmt = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
        const todayStr = fmt(today);
        const yestStr = fmt(new Date(today.getTime() - 86400000));
        if (dayStr === todayStr) return '今天';
        if (dayStr === yestStr) return '昨天';
        const parts = dayStr.split('-');
        return parts.length === 3 ? `${parts[1]}-${parts[2]}` : dayStr;
    }

    function updateLogs(logEntries) {
        // 检查数据是否实际发生变化
        // 缓存键并入当前日期：日期分组标题经 formatLogDayLabel() 渲染为"今天/昨天"，
        // 取决于当前日期而非数据本身。跨过午夜后数据可能一字未变但标签语义已过期，
        // 只比数据会跳过重绘，导致昨天的记录一直挂着"今天"。
        const logsStr = new Date().toDateString() + '|' + JSON.stringify(logEntries);
        if (window._lastLogsStr === logsStr) {
            console.log("Logs data unchanged, skipping update");
            return;
        }
        window._lastLogsStr = logsStr;

        const container = elements.orderLog;
        const prevScrollTop = container.scrollTop;

        elements.logLoading.classList.add('hidden');
        elements.logError.classList.add('hidden');

        if (!Array.isArray(logEntries) || logEntries.length === 0) {
            container.innerHTML = '<div class="log-empty">暂无交易记录</div>';
            return;
        }

        const parts = [];
        let lastDay = null;

        // 总行宽 100%, 小数宽 11px, 简写标记 width/number 设 0 即去掉列
        parts.push(
          `<div class="log-head">` +
            `<span class="log-col-name">股票</span>` +
            `<span class="log-col-dir"></span>` +
            `<span class="log-col-money">金额</span>` +
            `<span class="log-col-price">价×量</span>` +
            `<span class="log-col-tag">策略</span>` +
            `<span class="log-col-time"></span>` +
          `</div>`
        );

        logEntries.forEach(entry => {
            if (typeof entry !== 'object' || entry === null) return;

            const tradeTime = entry.trade_time || '';
            const dayPart = tradeTime.slice(0, 10);
            const timePart = tradeTime.slice(11, 16);   // HH:MM（mm:ss 在窄列太累赘）

            if (dayPart && dayPart !== lastDay) {
                lastDay = dayPart;
                parts.push(`<div class="log-day-header">${escapeLogHtml(formatLogDayLabel(dayPart))}</div>`);
            }

            const isBuy = entry.trade_type === 'BUY';
            const isSell = entry.trade_type === 'SELL';
            const sideText = isBuy ? 'B' : (isSell ? 'S' : escapeLogHtml(entry.trade_type || '?'));
            const sideClass = isBuy ? 'log-side-buy' : (isSell ? 'log-side-sell' : '');

            const price = entry.price != null ? Number(entry.price).toFixed(2) : '--';
            const volume = entry.volume != null ? Number(entry.volume).toLocaleString('zh-CN') : '--';

            let amount = entry.amount;
            if (amount == null && entry.price != null && entry.volume != null) {
                amount = Number(entry.price) * Number(entry.volume);
            }
            const amountText = amount != null
                ? Number(amount).toLocaleString('zh-CN', { maximumFractionDigits: 0 })
                : '--';

            const strategyRaw = entry.strategy || '';
            const strategyLabel = LOG_STRATEGY_LABELS[strategyRaw] || strategyRaw;
            const strategyClass = getLogStrategyClass(strategyLabel);

            const sideTitle = isBuy ? '买入' : (isSell ? '卖出' : escapeLogHtml(entry.trade_type || ''));
            const name = escapeLogHtml(entry.stock_name || entry.stock_code || '');
            const code = escapeLogHtml(entry.stock_code || '');
            // 单行紧凑：B/S | 平安银行 | ¥31,500 | 10.50×3000 | 网格 | HH:MM
            parts.push(
                   `<div class="log-row ${strategyClass}" title="${sideTitle} ${name} ${code}  ¥${amountText}  ${price}×${volume}  ${strategyLabel}">` +
                   `<span class="log-col-name cursor-help" onmouseenter="showAdviceTooltip(event, '${code}')" onmouseleave="hideAdviceTooltip()">${name}</span>` +
                    `<span class="log-col-dir ${sideClass}">${sideText}</span>` +
                    `<span class="log-col-money ${strategyClass}">${amountText}</span>` +
                    `<span class="log-col-price">${price}×${volume}</span>` +
                    `<span class="log-col-tag ${strategyClass}">${escapeLogHtml(strategyLabel)}</span>` +
                    `<span class="log-col-time">${timePart}</span>` +
                `</div>`
            );
        });

        container.innerHTML = parts.join('');
        container.scrollTop = prevScrollTop;
        console.log("Logs updated with new data");
    }

    // --- 数据获取函数 ---
    async function fetchConfig() {
        try {
            const data = await apiRequest(API_ENDPOINTS.getConfig);
            if (data.status === 'success') {
                updateConfigForm(data.data);
                
                // 保存参数范围
                if (data.ranges) {
                    paramRanges = data.ranges;
                    // 添加参数验证监听器
                    addParameterValidationListeners();
                }
            } else {
                showMessage("加载配置失败: " + (data.message || "未知错误"), 'error');
            }
        } catch (error) {
            showMessage("加载配置失败", 'error');
        }
    }

    async function fetchStatus() {
        // 如果已经有请求在进行中，则跳过
        if (requestLocks.status) {
            console.log('Status request already in progress, skipping');
            return;
        }

        // 最小刷新间隔检查 - 3秒
        const now = Date.now();
        if (now - lastDataUpdateTimestamps.status < 3000) {
            console.log('Status data recently updated, skipping');
            return;
        }

        // 标记请求开始
        requestLocks.status = true;

        try {
            const data = await apiRequest(API_ENDPOINTS.getStatus);
            if (data.status === 'success') {
                updateStatusDisplay(data);
                lastDataUpdateTimestamps.status = Date.now();
            } else {
                showMessage("加载状态信息失败: " + (data.message || "未知错误"), 'error');
                // 不自动重置监控状态，保持用户设置
                // updateStatusDisplay({ isMonitoring: false, account: {} });
            }
        } catch (error) {
            showMessage("加载状态信息失败", 'error');
            // 不自动重置监控状态，保持用户设置
            // updateStatusDisplay({ isMonitoring: false, account: {} });
        } finally {
            // 释放请求锁定，添加小延迟避免立即重复请求
            setTimeout(() => {
                requestLocks.status = false;
            }, 1000);
        }
    }

    // 添加版本号跟踪
    let currentHoldingsVersion = 0;
    // ⭐ 不再需要activeGridSessions变量，直接使用后端返回的grid_session_active字段

    // 修改数据获取函数
    async function fetchHoldings() {
        // 如果已经有请求在进行中，则跳过
        if (requestLocks.holdings) {
            console.log('Holdings request already in progress, skipping');
            return;
        }

        // 标记请求开始
        requestLocks.holdings = true;

        try {
            // 带版本号的请求
            const url = `${API_ENDPOINTS.getPositionsAll}?version=${currentHoldingsVersion}`;
            const data = await apiRequest(url);

            // 检查是否有数据变化
            if (data.no_change) {
                console.log('Holdings data unchanged, skipping update');
                lastDataUpdateTimestamps.holdings = Date.now();
                return;
            }

            // 更新版本号
            if (data.data_version) {
                currentHoldingsVersion = data.data_version;
                console.log(`Holdings data updated to version: ${currentHoldingsVersion}`);
            }

            // ⭐ 不再需要单独调用/api/grid/sessions，因为/api/positions响应已包含grid_session_active字段

            if (data.status === 'success' && Array.isArray(data.data)) {
                updateHoldingsTable(data.data);
                lastDataUpdateTimestamps.holdings = Date.now();

                // 更新网格交易状态
                await updateAllGridTradingStatus();
            } else {
                throw new Error(data.message || '数据格式错误');
            }

        } catch (error) {
            console.error('Error fetching holdings:', error);
        } finally {
            // 立即释放锁，移除1秒延迟以支持快速刷新
            requestLocks.holdings = false;
        }
    }

    async function fetchLogs() {  
        // 如果已经有请求在进行中，则跳过
        if (requestLocks.logs) {
            console.log('Logs request already in progress, skipping');
            return;
        }

        // 最小刷新间隔检查 - 3秒
        const now = Date.now();
        if (now - lastDataUpdateTimestamps.logs < 3000) {
            console.log('Logs data recently updated, skipping');
            return;
        }

        // 标记请求开始
        requestLocks.logs = true;

        // 使用延迟显示加载状态
        let loadingTimer = null;

        // 仅在加载时间超过300ms时才显示加载提示
        if (!elements.logLoading.classList.contains('shown')) {
            loadingTimer = setTimeout(() => {
                elements.logLoading.classList.remove('hidden');
                elements.logLoading.classList.add('shown');
            }, 300);
        }

        try {
            const data = await apiRequest(API_ENDPOINTS.getTradeRecords);
            
            // 取消加载提示定时器
            if (loadingTimer) clearTimeout(loadingTimer);
            
            if (data.status === 'success' && Array.isArray(data.data)) {
                // 更新日志内容
                updateLogs(data.data);
                lastDataUpdateTimestamps.logs = Date.now();
            } else {
                throw new Error(data.message || '数据格式错误');
            }
            
            // 短暂延迟后隐藏加载提示
            setTimeout(() => {
                elements.logLoading.classList.add('hidden');
                elements.logLoading.classList.remove('shown');
            }, 300);
        } catch (error) {
            // 取消加载提示定时器
            if (loadingTimer) clearTimeout(loadingTimer);
            
            elements.logLoading.classList.add('hidden');
            elements.logLoading.classList.remove('shown');
            
            // 显示错误信息
            elements.logError.classList.remove('hidden');
            elements.logError.textContent = `加载失败: ${error.message}`;
            
            // 5秒后自动隐藏错误信息
            setTimeout(() => {
                elements.logError.classList.add('hidden');
            }, 5000);
            
            showMessage("加载交易记录失败", 'error');
        } finally {
            // 释放请求锁定，添加小延迟避免立即重复请求
            setTimeout(() => {
                requestLocks.logs = false;
            }, 1000);
        }
    }

    // --- 连接状态检测 - 修改后只影响连接状态指示器，不影响监控状态 ---
    function updateConnectionStatus(isConnected) {
        // 更新连接状态
        isApiConnected = isConnected;
        
        // 只更新UI显示，不影响监控状态
        if (isConnected) {
            elements.connectionStatus.textContent = "QMT已连接";
            elements.connectionStatus.classList.remove('disconnected');
            elements.connectionStatus.classList.add('connected');
        } else {
            elements.connectionStatus.textContent = "QMT未连接";
            elements.connectionStatus.classList.remove('connected');
            elements.connectionStatus.classList.add('disconnected');
        }
    }

    // 添加节流的API连接检测
    const throttledCheckApiConnection = throttle(async function() {
        try {
            console.log("Checking API connection at:", API_ENDPOINTS.checkConnection);
            const response = await apiFetch(API_ENDPOINTS.checkConnection);
            if (!response.ok) {
                throw new Error(`HTTP error! status: ${response.status}`);
            }
            const data = await response.json();
            console.log("Connection check response:", data);
            
            // 只更新连接状态指示器，不影响监控状态
            updateConnectionStatus(data.connected);
            const indicator = document.getElementById('statusIndicator');
            if (indicator && data.ipc) {
                const sources = ['heartbeat', 'account', 'quotes'].filter(key => !data.ipc[key]?.available);
                indicator.title = sources.length ? 'IPC 数据待恢复：'
                    + sources.map(key => ({heartbeat: '心跳', account: '账户', quotes: '行情'}[key])).join('、')
                    : data.ipc.ready ? 'IPC 数据已就绪' : 'IPC 个股行情待更新';
            }
        } catch (error) {
            console.error("Error checking API connection:", error);
            updateConnectionStatus(false);
        } finally {
            // 继续轮询连接状态
            setTimeout(throttledCheckApiConnection, 5000);
        }
    }, 5000);


    // --- 操作处理函数 ---
    // 全局自动操作总开关：控制所有自动策略是否产生新交易动作
    async function handleToggleMonitor() {
        await setGlobalAutoOperation(!isMonitoring);
    }

    // 获取所有配置表单的值
    function getConfigData() {
        return {
            singleBuyAmount: parseFloat(elements.singleBuyAmount.value) || 35000,
            firstProfitSell: parseFloat(elements.firstProfitSell.value) || 5.0,
            firstProfitSellEnabled: elements.firstProfitSellEnabled.checked,
            stockGainSellPencent: parseFloat(elements.stockGainSellPencent.value) || 60.0,
            firstProfitSellPencent: elements.firstProfitSellPencent.checked,
            allowBuy: elements.allowBuy.checked,
            allowSell: elements.allowSell.checked,
            stopLossBuy: parseFloat(elements.stopLossBuy.value) || 5.0,
            stopLossBuyEnabled: elements.stopLossBuyEnabled.checked,
            stockStopLoss: parseFloat(elements.stockStopLoss.value) || 7.0,
            StopLossEnabled: elements.StopLossEnabled.checked,
            singleStockMaxPosition: parseFloat(elements.singleStockMaxPosition.value) || 70000,
            totalMaxPosition: parseFloat(elements.totalMaxPosition.value) || 400000,
            globalAllowBuySell: elements.globalAllowBuySell.checked,
            globalAllowGridTrading: elements.globalAllowGridTrading.checked,
            simulationMode: elements.simulationMode.checked
        };
    }

    async function handleSaveConfig() {
        // 先验证表单数据
        if (!validateForm()) {
            showMessage("请检查配置参数，修正错误后再保存", 'error');
            return;
        }

        const configData = getConfigData();
        console.log("Saving config:", configData);
        showMessage("保存配置中...", 'loading', 0);
        elements.saveConfigBtn.disabled = true;

        try {
            const data = await apiRequest(API_ENDPOINTS.saveConfig, {
                method: 'POST',                
                body: JSON.stringify(configData),
            });
            
            if (data.status === 'success') {
                showMessage(data.message || "配置已保存", 'success');
                
                // 更新模拟交易模式状态
                isSimulationMode = configData.simulationMode;
                updateSimulationModeUI();
                
                // 更新自动交易状态
                isAutoTradingEnabled = configData.globalAllowBuySell;
                isGridTradingEnabled = configData.globalAllowGridTrading;
            } else {
                showMessage(data.message || "保存失败", 'error');
                
                // 如果有验证错误，显示详细信息
                if (data.errors && Array.isArray(data.errors)) {
                    showMessage(`参数错误: ${data.errors.join(', ')}`, 'error');
                }
            }
        } catch (error) {
            // 错误已由apiRequest处理
        } finally {
            elements.saveConfigBtn.disabled = false;
            // 3秒后清除消息
            setTimeout(() => {
                elements.messageArea.innerHTML = '';
            }, 3000);
        }
    }

    // 添加参数即时同步函数
    function syncParameterToBackend(paramName, value) {
        // 创建只包含变更参数的对象
        const paramData = {
            [paramName]: value
        };
        
        console.log(`同步参数到后台: ${paramName} = ${value}`);
        
        // 调用保存配置API，只发送变更的参数
        apiRequest(API_ENDPOINTS.saveConfig, {
            method: 'POST',
            body: JSON.stringify(paramData)
        })
        .then(data => {
            if (data.status === 'success') {
                console.log(`参数 ${paramName} 已同步到后台`);
            } else {
                console.error(`参数同步失败: ${data.message}`);
            }
        })
        .catch(error => {
            console.error(`同步参数时出错: ${error}`);
        });
    }

    // 使用节流防止频繁发送请求
    const throttledSyncParameter = throttle(syncParameterToBackend, 500);

    async function handleClearLogs() {
        if (!confirm("⚠️ 确定要清空所有日志吗？\n\n此操作不可撤销！")) return;
        showMessage("清空日志中...", 'loading', 0);
        elements.clearLogBtn.disabled = true;
        try {
            const data = await apiRequest(API_ENDPOINTS.clearLogs, { method: 'POST' });
            
            if (data.status === 'success') {
                showMessage(data.message || "日志已清空", 'success');
                elements.orderLog.innerHTML = '<div class="log-empty">暂无交易记录</div>'; // 立即清空前端显示
                window._lastLogsStr = ''; // 重置日志缓存
            } else {
                showMessage(data.message || "清空日志失败", 'error');
            }
        } catch (error) {
            // 错误已由apiRequest处理
        } finally {
            elements.clearLogBtn.disabled = false;
            // 3秒后清除消息
            setTimeout(() => {
                elements.messageArea.innerHTML = '';
            }, 3000);
        }
    }

    // 初始化持仓数据函数
    async function handleInitHoldings() {
        if (!confirm("⚠️ 危险操作警告！\n\n确定要初始化持仓数据吗？\n此操作将从QMT重新同步所有持仓数据。")) return;

        // 二次确认
        if (!confirm("再次确认：您真的要执行初始化持仓数据吗？")) return;

        // 构建 API 端点（基于当前页面的 origin）
        if (!API_ENDPOINTS.initPositions) _buildApiEndpoints();

        // 先验证表单数据
        if (!validateForm()) {
            showMessage("请检查配置参数，修正错误后再初始化持仓", 'error');
            return;
        }

        elements.initHoldingsBtn.disabled = true;
        const originalText = elements.initHoldingsBtn.textContent;
        elements.initHoldingsBtn.textContent = "初始化中...";
        showMessage("正在初始化持仓数据...", 'loading', 0);

        try {
            const configData = getConfigData();
            const data = await apiRequest(API_ENDPOINTS.initHoldings, {                
                method: 'POST',
                body: JSON.stringify(configData),
            });
            
            if (data.status === 'success') {
                showMessage(data.message || "持仓数据初始化成功", 'success');
                
                // 重置请求锁定状态
                requestLocks.holdings = false;
                
                // 强制刷新持仓数据和账户状态
                await fetchHoldings(); 
                await fetchStatus();
            } else {
                showMessage(data.message || "初始化持仓数据失败", 'error');
            }
        } catch (error) {
            // 错误已由apiRequest处理
        } finally {
            elements.initHoldingsBtn.disabled = false;
            elements.initHoldingsBtn.textContent = originalText;
            // 3秒后清除消息
            setTimeout(() => {
                elements.messageArea.innerHTML = '';
            }, 3000);
        }
    }

    // 通用操作处理
    async function handleGenericAction(button, endpoint, confirmationMessage) {
        if (confirmationMessage && !confirm(confirmationMessage)) return;

        button.disabled = true;
        const originalText = button.textContent;
        button.textContent = "处理中...";
        showMessage("正在执行操作...", 'loading', 0);

        try {
            const data = await apiRequest(endpoint, { method: 'POST' });            
            
            if (data.status === 'success') {
                showMessage(data.message || "操作成功", 'success');
                
                // 重置请求锁定状态
                requestLocks.holdings = false;
                requestLocks.logs = false;
                
                // 根据操作类型刷新相关数据
                if (endpoint === API_ENDPOINTS.clearCurrentData || endpoint === API_ENDPOINTS.clearBuySellData) {
                    await fetchHoldings(); // 刷新持仓数据
                }
                if (endpoint === API_ENDPOINTS.importSavedData) {
                    await fetchAllData(); // 导入数据后刷新所有数据
                }
            } else {
                showMessage(data.message || "操作失败", 'error');
            }
        } catch (error) {
            // 错误已由apiRequest处理
        } finally {
            button.disabled = false;
            button.textContent = originalText;
            // 3秒后清除消息
            setTimeout(() => {
                elements.messageArea.innerHTML = '';
            }, 3000);
        }
    }

    async function handleExecuteBuy() {
        // 先验证交易量
        const quantity = parseInt(elements.buyQuantity.value) || 0;
        if (quantity <= 0) {
            showMessage("请输入有效的买入数量", "error");
            return;
        }
        
        const strategy = elements.buyStrategy.value;
        
        // 根据不同策略显示不同对话框
        if (strategy === 'random_pool') {
            await handleRandomPoolBuy(quantity);
        } else if (strategy === 'custom_stock') {
            handleCustomStockBuy(quantity);
        }
    }

    // --- 轮询机制 - 修改后确保只依赖于isMonitoring状态 ---
    function startPolling() {
        if (pollingIntervalId) {
            console.log("已存在轮询，停止旧轮询");
            clearInterval(pollingIntervalId);
            pollingIntervalId = null;
        }

        // 设置适当的轮询间隔
        POLLING_INTERVAL = isPageActive ? ACTIVE_POLLING_INTERVAL : INACTIVE_POLLING_INTERVAL;

        // 确保轮询间隔至少为3秒
        const actualInterval = Math.max(POLLING_INTERVAL, 3000);

        console.log(`Starting data polling with interval: ${actualInterval}ms`);

        // 先立即轮询一次
        pollData();

        pollingIntervalId = setInterval(pollData, actualInterval);

        console.log(`Polling started with interval: ${actualInterval}ms`);  
    }

    function stopPolling() {
        if (!pollingIntervalId) return; // 未在轮询
        console.log("Stopping data polling.");
        clearInterval(pollingIntervalId);
        pollingIntervalId = null;
    }

    function getOrderLogRefreshInterval() {
        return isPageActive ? DATA_REFRESH_INTERVALS.logs : INACTIVE_POLLING_INTERVAL;
    }

    function startOrderLogRefresh() {
        if (logRefreshIntervalId) {
            clearInterval(logRefreshIntervalId);
            logRefreshIntervalId = null;
        }

        const refreshInterval = getOrderLogRefreshInterval();
        logRefreshIntervalId = setInterval(() => {
            fetchLogs();
        }, refreshInterval);

        console.log(`Order log refresh started with interval: ${refreshInterval}ms`);
    }

    async function pollData() {
        if (!isMonitoring) {
            console.log("Monitor is off, stopping polling");
            stopPolling();
            return;
        }
        
        console.log("Polling for data updates...");
    
        try {
            const now = Date.now();
            
            const statusInterval = sseHealthy ? STATUS_POLL_INTERVAL_SSE_OK : STATUS_POLL_INTERVAL_SSE_DOWN;
            const logsInterval = sseHealthy ? LOGS_POLL_INTERVAL_SSE_OK : LOGS_POLL_INTERVAL_SSE_DOWN;
            const holdingsInterval = sseHealthy ? HOLDINGS_POLL_INTERVAL_SSE_OK : HOLDINGS_POLL_INTERVAL_SSE_DOWN;

            // 只轮询状态和日志，持仓数据主要靠SSE推送
            if (!requestLocks.status && now - lastDataUpdateTimestamps.status >= statusInterval) {
                await fetchStatus();
                await new Promise(r => setTimeout(r, 200));
            }
            
            if (!requestLocks.logs && now - lastDataUpdateTimestamps.logs >= logsInterval) {
                await fetchLogs();
            }
            
            // 持仓数据降低轮询频率，主要依赖SSE推送
            if (!requestLocks.holdings && now - lastDataUpdateTimestamps.holdings >= holdingsInterval) {
                await fetchHoldings();
            }
            
        } catch (error) {
            console.error("Poll cycle error:", error);
        }
    
        console.log("Polling cycle finished.");
    }

    // --- 浏览器性能检测 ---
    function checkBrowserPerformance() {
        // 检测帧率
        let lastTime = performance.now();
        let frames = 0;
        let fps = 0;

        function checkFrame() {
            frames++;
            const time = performance.now();
            
            if (time > lastTime + 1000) {
                fps = Math.round((frames * 1000) / (time - lastTime));
                console.log(`Current FPS: ${fps}`);
                
                // 根据帧率调整UI更新策略
                if (fps < 30) {
                    // 低性能模式
                    document.body.classList.add('low-performance-mode');
                    // 减少动画和视觉效果
                    POLLING_INTERVAL = Math.max(POLLING_INTERVAL, 10000); // 降低轮询频率
                    if (pollingIntervalId) {
                        stopPolling();
                        startPolling();
                    }
                } else {
                    document.body.classList.remove('low-performance-mode');
                }
                
                frames = 0;
                lastTime = time;
            }
            
            requestAnimationFrame(checkFrame);
        }

        requestAnimationFrame(checkFrame);
    }

    function scheduleSSEReconnect(delayMs = 5000) {
        if (sseReconnectTimer) {
            clearTimeout(sseReconnectTimer);
            sseReconnectTimer = null;
        }
        sseReconnectTimer = setTimeout(() => {
            initSSE();
        }, delayMs);
    }

    function parseSSEData(eventText) {
        const dataLines = eventText
            .split(/\r?\n/)
            .filter(line => line.startsWith('data:'))
            .map(line => line.slice(5).trimStart());
        return dataLines.length ? dataLines.join('\n') : null;
    }

    function handleSSEPayload(payload) {
        try {
            sseHealthy = true;

            const data = JSON.parse(payload);
            console.log('SSE update received:', data);

            // 更新账户信息
            if (data.account_info) {
                updateQuickAccountInfo(data.account_info);
            }

            // 更新监控状态
            if (data.monitoring) {
                updateMonitoringInfo(data.monitoring);
            }

            // 处理持仓数据变化通知
            if (data.positions_update && data.positions_update.changed) {
                console.log(`Received positions update notification: v${data.positions_update.version}`);
                setTimeout(() => {
                    if (!requestLocks.holdings) {
                        fetchHoldings();
                    }
                }, 100);
            }
        } catch (e) {
            console.error('SSE data parse error:', e);
        }
    }

    // --- SSE连接：使用 fetch 流读取，确保公网模式也能携带 X-API-Token ---
    function initSSE() {
        if (sseConnection) {
            sseConnection.close();
        }
        if (sseHeartbeatTimer) {
            clearInterval(sseHeartbeatTimer);
            sseHeartbeatTimer = null;
        }
        if (sseReconnectTimer) {
            clearTimeout(sseReconnectTimer);
            sseReconnectTimer = null;
        }
        sseHealthy = false;

        const sseURL = `${API_BASE_URL}/api/sse`;
        const abortController = new AbortController();
        sseConnection = {
            close: () => abortController.abort()
        };

        let lastSSEMessageTime = Date.now();

        // SSE心跳检测：每10秒检查SSE是否存活
        sseHeartbeatTimer = setInterval(() => {
            const elapsed = Date.now() - lastSSEMessageTime;
            if (elapsed > SSE_HEARTBEAT_TIMEOUT) {
                console.warn(`⚠️ SSE heartbeat timeout (${Math.round(elapsed/1000)}s), reconnecting...`);
                sseHealthy = false;
                if (sseConnection) {
                    sseConnection.close();
                }
                scheduleSSEReconnect(1000);
            }
        }, SSE_HEARTBEAT_CHECK_INTERVAL);

        (async () => {
            try {
                const response = await apiFetch(sseURL, {
                    method: 'GET',
                    headers: { 'Accept': 'text/event-stream' },
                    signal: abortController.signal,
                });
                if (!response.ok) {
                    throw new Error(`HTTP error! Status: ${response.status}`);
                }
                if (!response.body) {
                    throw new Error('当前浏览器不支持流式 SSE 响应');
                }

                const reader = response.body.getReader();
                const decoder = new TextDecoder('utf-8');
                let buffer = '';

                while (true) {
                    const { value, done } = await reader.read();
                    if (done) break;

                    lastSSEMessageTime = Date.now();
                    buffer += decoder.decode(value, { stream: true });
                    const events = buffer.split(/\r?\n\r?\n/);
                    buffer = events.pop() || '';

                    events.forEach(eventText => {
                        const payload = parseSSEData(eventText);
                        if (payload) {
                            lastSSEMessageTime = Date.now();
                            handleSSEPayload(payload);
                        }
                    });
                }

                buffer += decoder.decode();
                const payload = parseSSEData(buffer);
                if (payload) {
                    handleSSEPayload(payload);
                }
                if (!abortController.signal.aborted) {
                    throw new Error('SSE stream ended');
                }
            } catch (error) {
                if (abortController.signal.aborted) {
                    return;
                }
                console.error('SSE connection error:', error);
                sseHealthy = false;
                scheduleSSEReconnect(5000);
            }
        })();
    }

    // --- 事件监听器 ---
    elements.toggleMonitorBtn.addEventListener('click', handleToggleMonitor);
    elements.saveConfigBtn.addEventListener('click', handleSaveConfig);
    elements.clearLogBtn.addEventListener('click', handleClearLogs);
    elements.clearCurrentDataBtn.addEventListener('click', () => handleGenericAction(
        elements.clearCurrentDataBtn,
        API_ENDPOINTS.clearCurrentData,
        "⚠️ 警告：确定要清空当前数据吗？\n\n此操作不可撤销！"
    ));
    elements.clearBuySellDataBtn.addEventListener('click', async () => {
        // 危险操作：需要二次确认
        if (!confirm("⚠️⚠️⚠️ 危险操作警告！⚠️⚠️⚠️\n\n您即将清空全部买入/卖出日志！\n这将删除所有交易记录，不会清空持仓数据。\n\n此操作不可撤销！确定继续吗？")) return;

        if (!confirm("最后确认：您真的要清空全部买入/卖出日志吗？")) return;

        await handleGenericAction(
            elements.clearBuySellDataBtn,
            API_ENDPOINTS.clearBuySellData,
            null // 已经确认过了，不需要再次确认
        );
    });
    elements.importDataBtn.addEventListener('click', () => handleGenericAction(
        elements.importDataBtn,
        API_ENDPOINTS.importSavedData,
        "确定要导入已保存的数据吗？当前设置和持仓将被覆盖。"
    ));
    elements.initHoldingsBtn.addEventListener('click', handleInitHoldings);
    elements.executeBuyBtn.addEventListener('click', handleExecuteBuy);

    // 持仓表格首列表头为"网格"文本（全选功能已移除）

    // API Token localStorage 持久化
    const _savedToken = localStorage.getItem('qmt_api_token');
    if (_savedToken && elements.apiToken) elements.apiToken.value = _savedToken;
    const _persistApiToken = () => {
        localStorage.setItem('qmt_api_token', elements.apiToken.value.trim());
    };
    if (elements.apiToken) {
        elements.apiToken.addEventListener('input', _persistApiToken);
        elements.apiToken.addEventListener('change', _persistApiToken);
    }

    // --- 初始数据加载 ---
    async function fetchAllData() {
        _buildApiEndpoints();

        showMessage("正在加载初始数据...", 'loading', 0);

        try {
            // 顺序加载而非并行，避免过多并发请求
            await fetchConfig();
            await new Promise(r => setTimeout(r, 200));
            
            await fetchStatus();
            await new Promise(r => setTimeout(r, 200));
            
            await fetchHoldings();
            await new Promise(r => setTimeout(r, 200));
            
            await fetchLogs();
            
            showMessage("数据加载完成", 'success', 2000);
        } catch (error) {
            showMessage("部分数据加载失败", 'error', 3000);
        }

        startOrderLogRefresh();

        // 如果监控状态为开启，则自动启动轮询
        if (isMonitoring) {
            startPolling();
        }

        // 启动SSE
        setTimeout(() => {
            initSSE();
        }, 1000);

        // 检测浏览器性能
        setTimeout(checkBrowserPerformance, 5000);

        // 开始API连接检查
        setTimeout(throttledCheckApiConnection, 2000);
    }

    // ============ 网格交易相关函数 ============

    // ⭐ 事件处理器存储变量（函数级作用域，用于移除旧监听器）
    let gridConfirmHandler = null;
    let gridCancelHandler = null;

    function formatGridDeviationText(currentPrice, centerPrice) {
        const current = Number(currentPrice || 0);
        const center = Number(centerPrice || 0);
        if (current <= 0 || center <= 0) {
            return { text: '', className: 'ml-2 text-xs font-semibold text-gray-500' };
        }
        const deviation = calculateDeviation(center, current);
        const sign = deviation > 0 ? '+' : '';
        let className = 'ml-2 text-xs font-semibold ';
        if (Math.abs(deviation) >= 10) {
            className += 'text-amber-600';
        } else if (deviation > 0) {
            className += 'text-red-600';
        } else if (deviation < 0) {
            className += 'text-green-600';
        } else {
            className += 'text-gray-500';
        }
        return {
            text: `偏离 ${sign}${deviation.toFixed(2)}%`,
            className
        };
    }

    function updateGridPriceDeviation(currentPrice, centerPrice) {
        const deviationEl = document.getElementById('gridCurrentPriceDeviation');
        if (!deviationEl) return;
        const rendered = formatGridDeviationText(currentPrice, centerPrice);
        deviationEl.textContent = rendered.text;
        deviationEl.className = rendered.className;
    }

    function updateGridAutoToggleUI(enabled) {
        const autoCheckbox = document.getElementById('gridAutoEnabled');
        const autoLabel = document.getElementById('gridAutoStatusLabel');
        if (autoCheckbox) {
            autoCheckbox.checked = enabled;
        }
        if (autoLabel) {
            autoLabel.textContent = enabled ? '自动' : '暂停';
            autoLabel.className = enabled
                ? 'ml-2 inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold bg-green-100 text-green-700'
                : 'ml-2 inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold bg-slate-200 text-slate-600';
        }
    }

    async function setGridSessionEnabled(sessionId, enabled) {
        const response = await apiFetch(`${API_BASE_URL}/api/grid/session/${sessionId}/enabled`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                ...(elements.apiToken?.value.trim() ? { 'X-API-Token': elements.apiToken.value.trim() } : {})
            },
            body: JSON.stringify({ enabled })
        });
        const result = await response.json();
        if (!response.ok || !result.success) {
            throw new Error(result.error || '更新网格自动开关失败');
        }
        return result;
    }

    // 解析个股「动态止盈止损」开关状态：后端返回 0/1（或缺失），缺失视为开启（向后兼容）
    function isStopProfitEnabled(stock) {
        const v = stock ? stock.stop_profit_enabled : undefined;
        if (v === undefined || v === null) return true;
        return !(v === 0 || v === false || v === '0' || v === 'false');
    }

    async function setStopProfitEnabled(stockCode, enabled) {
        const response = await apiFetch(`${API_BASE_URL}/api/holdings/stop_profit`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                ...(elements.apiToken?.value.trim() ? { 'X-API-Token': elements.apiToken.value.trim() } : {})
            },
            body: JSON.stringify({ stock_code: stockCode, enabled })
        });
        const result = await response.json();
        if (!response.ok || result.status !== 'success') {
            throw new Error(result.message || '更新动态止盈止损开关失败');
        }
        return result;
    }

    /**
     * 显示网格交易配置对话框
     * @param {string} stockCode - 股票代码
     */
    async function showGridConfigDialog(stockCode) {
        // ⭐ 前置检查：允许自动网格未启用时直接引导，避免后端 grid_manager=None 报错
        if (!isGridTradingEnabled) {
            showMessage('⚠️ 请先勾选「允许自动网格」后，再配置个股网格交易', 'warning', 6000);
            return;
        }
        const normalizedCode = normalizeStockCode(stockCode);
        if (!normalizedCode) {
            showMessage('股票代码无效', 'error');
            return;
        }
        // 显示loading覆盖层
        const loadingOverlay = document.getElementById('gridConfigLoading');
        if (loadingOverlay) {
            loadingOverlay.classList.remove('hidden');
        }

        try {
            // 从DOM中获取持仓信息
            const row = document.querySelector(`tr[data-stock-code="${normalizedCode}"]`);
            if (!row) {
                showMessage('未找到该股票持仓信息', 'error');
                // 隐藏loading覆盖层
                if (loadingOverlay) {
                    loadingOverlay.classList.add('hidden');
                }
                // 恢复checkbox状态
                const checkbox = document.querySelector(`.holding-checkbox[data-stock-code="${normalizedCode}"]`);
                if (checkbox) {
                    const hasActiveGrid = gridTradingStatus[normalizedCode]?.status === 'active';
                    checkbox.checked = hasActiveGrid;
                }
                return;
            }

            // 从DOM中提取价格信息
            const cells = row.querySelectorAll('td');
            const currentPrice = cells[4] ? parseFloat(cells[4].textContent) : 0;
            const costPrice = cells[5] ? parseFloat(cells[5].textContent) : 0;

            // ⭐ 价格容错处理：支持盘前时间为0的情况
            let centerPrice = currentPrice;

            if (centerPrice <= 0) {
                // 尝试使用成本价作为中心价
                if (costPrice > 0) {
                    centerPrice = costPrice;
                    showMessage(`当前价格不可用，使用成本价作为网格中心价`, 'warning');
                } else {
                    // 两种价格都不可用，允许继续但不设置默认中心价
                    centerPrice = 0;
                    priceSource = '待手动设置';
                    showMessage(`当前价格和成本价都不可用，请在配置对话框中手动设置网格中心价`, 'warning');
                }
            }

            // ⭐ 使用新的 /api/grid/session/<stock_code> API 直接获取该股票的会话状态
            const sessionResponse = await apiFetch(`${API_BASE_URL}/api/grid/session/${normalizedCode}`);
            if (!sessionResponse.ok) {
                throw new Error('获取网格会话状态失败');
            }

            const sessionData = await sessionResponse.json();

            if (!sessionData.success) {
                throw new Error(sessionData.error || '获取网格会话状态失败');
            }

            // 隐藏loading覆盖层
            if (loadingOverlay) {
                loadingOverlay.classList.add('hidden');
            }

            const hasActiveSession = sessionData.has_session;
            let config = sessionData.config;  // ⭐ API直接返回配置（小数格式，前端乘以100显示）
            const activeSessionId = sessionData.session_id;
            const sessionEnabled = sessionData.enabled !== false && (!config || config.enabled !== false);
            const stats = sessionData.stats || {};

            // ⭐ 调试日志
            console.log('网格会话数据:', {
                stockCode: normalizedCode,
                hasActiveSession,
                activeSessionId,
                config
            });

            // 填充对话框信息
            document.getElementById('gridStockCode').textContent = normalizedCode;

            // ⭐ 显示实时市场价（移除来源说明，界面已明确标注）
            const centerPriceInput = document.getElementById('gridCenterPriceInput');
            const activeCenterPrice = hasActiveSession
                ? Number(stats.current_center_price || config?.center_price || 0)
                : 0;

            // ⭐ 优化: 如果有active session，输入框显示已保存的center_price，否则显示实时市场价
            if (hasActiveSession && config && config.center_price) {
                // 有active session: 显示已保存的配置
                document.getElementById('gridCurrentPrice').textContent = `¥${centerPrice.toFixed(2)}`;
                centerPriceInput.value = parseFloat(config.center_price).toFixed(2);
                updateGridPriceDeviation(centerPrice, activeCenterPrice);
            } else if (centerPrice > 0) {
                // 无active session: 显示实时市场价
                document.getElementById('gridCurrentPrice').textContent = `¥${centerPrice.toFixed(2)}`;
                centerPriceInput.value = centerPrice.toFixed(2);
                updateGridPriceDeviation(centerPrice, centerPriceInput.value);
            } else {
                document.getElementById('gridCurrentPrice').textContent = `价格不可用`;
                centerPriceInput.value = '';
                centerPriceInput.placeholder = '请手动输入网格中心价格';
                updateGridPriceDeviation(0, 0);
            }

            if (gridCenterPriceInputHandler) {
                centerPriceInput.removeEventListener('input', gridCenterPriceInputHandler);
            }
            gridCenterPriceInputHandler = () => {
                const compareCenter = hasActiveSession
                    ? activeCenterPrice
                    : parseFloat(centerPriceInput.value);
                updateGridPriceDeviation(centerPrice, compareCenter);
            };
            centerPriceInput.addEventListener('input', gridCenterPriceInputHandler);

            const autoToggleRow = document.getElementById('gridAutoToggleRow');
            const autoCheckbox = document.getElementById('gridAutoEnabled');
            if (autoToggleRow && autoCheckbox) {
                if (gridAutoToggleHandler) {
                    autoCheckbox.removeEventListener('change', gridAutoToggleHandler);
                }
                if (hasActiveSession) {
                    autoToggleRow.classList.remove('hidden');
                    updateGridAutoToggleUI(sessionEnabled);
                    gridAutoToggleHandler = async (event) => {
                        const nextEnabled = event.target.checked;
                        event.target.disabled = true;
                        try {
                            const result = await setGridSessionEnabled(activeSessionId, nextEnabled);
                            updateGridAutoToggleUI(result.enabled);
                            gridTradingStatus[normalizedCode] = {
                                ...(gridTradingStatus[normalizedCode] || {}),
                                sessionId: activeSessionId,
                                status: 'active',
                                enabled: result.enabled,
                                config,
                                lastUpdate: Date.now()
                            };
                            showMessage(result.message || (result.enabled ? '个股网格自动执行已开启' : '个股网格自动执行已关闭'), 'success');
                            await updateAllGridTradingStatus();
                        } catch (error) {
                            console.error('更新网格自动开关失败:', error);
                            updateGridAutoToggleUI(!nextEnabled);
                            showMessage('更新网格自动开关失败: ' + error.message, 'error');
                        } finally {
                            event.target.disabled = false;
                        }
                    };
                    autoCheckbox.addEventListener('change', gridAutoToggleHandler);
                } else {
                    autoToggleRow.classList.add('hidden');
                    autoCheckbox.checked = true;
                    gridAutoToggleHandler = null;
                }
            }

            // ⭐ 如果存在active session，显示原网格中心价
            const existingCenterPriceRow = document.getElementById('gridExistingCenterPriceRow');
            const existingCenterPriceSpan = document.getElementById('gridExistingCenterPrice');
            if (hasActiveSession && config && config.center_price) {
                existingCenterPriceRow.style.display = 'block';
                existingCenterPriceSpan.textContent = `¥${parseFloat(config.center_price).toFixed(2)}`;
                if (stats.current_center_price && Number(stats.current_center_price) !== Number(config.center_price)) {
                    existingCenterPriceSpan.textContent += ` / 当前 ¥${Number(stats.current_center_price).toFixed(2)}`;
                }
            } else {
                existingCenterPriceRow.style.display = 'none';
            }

            // ⭐ 验证config对象完整性，如果缺失字段使用默认值
            const defaultConfig = {
                price_interval: 0.05,  // 5%
                position_ratio: 0.25,  // 25%
                callback_ratio: 0.05,  // 5%
                max_investment: 10000,
                duration_days: 30,
                max_deviation: 0.10,  // 10%
                target_profit: 0.10,  // 10%
                stop_loss: -0.10  // -10%
            };

            // 如果config不存在或为空，使用默认配置
            if (!config || typeof config !== 'object') {
                console.warn('配置数据缺失，使用默认配置');
                config = defaultConfig;
            } else {
                // 合并配置，确保所有字段都存在
                config = { ...defaultConfig, ...config };
            }

            // ⭐ 配置是小数格式，乘以100转换为百分比显示
            document.getElementById('gridPriceInterval').value = (config.price_interval * 100).toFixed(2);
            document.getElementById('gridPositionRatio').value = (config.position_ratio * 100).toFixed(2);
            document.getElementById('gridCallbackRatio').value = (config.callback_ratio * 100).toFixed(2);
            document.getElementById('gridMaxInvestment').value = config.max_investment;
            document.getElementById('gridDurationDays').value = config.duration_days;
            document.getElementById('gridMaxDeviation').value = (config.max_deviation * 100).toFixed(0);
            document.getElementById('gridTargetProfit').value = (config.target_profit * 100).toFixed(0);
            document.getElementById('gridStopLoss').value = (config.stop_loss * 100).toFixed(0);  // ⭐ 负数转换为百分比

            // ⭐ 交易模式初始化（固定金额/固定股数）
            const holdingVolume = cells[9] ? (parseFloat(cells[9].textContent) || 0) : 0;
            const defaultFixedVolume = Math.max(100, Math.floor(holdingVolume * (config.position_ratio || 0.25) / 100) * 100);
            const fixedVolumeInput = document.getElementById('gridFixedVolume');
            const tradeModeHint = document.getElementById('gridTradeModeHint');

            // 绑定模式切换按钮（onclick 赋值天然幂等，不会累积监听器）
            document.getElementById('gridTradeModeAmountBtn').onclick = () => setGridTradeMode('amount');
            document.getElementById('gridTradeModeSharesBtn').onclick = () => setGridTradeMode('shares');

            let initialTradeMode = 'amount';
            if (hasActiveSession && config.trade_mode) {
                // 已有会话：回填已保存的模式与股数
                initialTradeMode = config.trade_mode === 'shares' ? 'shares' : 'amount';
                const savedVol = parseInt(config.fixed_volume) || 0;
                if (fixedVolumeInput) fixedVolumeInput.value = savedVol > 0 ? savedVol : defaultFixedVolume;
                if (tradeModeHint) tradeModeHint.textContent = '';
            } else {
                // 新会话：固定股数默认按 持仓总数×每档比例 兜底；按 MACD DEA 趋势给默认模式推荐
                if (fixedVolumeInput) fixedVolumeInput.value = defaultFixedVolume;
                try {
                    const adviceResp = await apiFetch(`${API_BASE_URL}/api/macd/advice?code=${normalizedCode}`);
                    const advice = await adviceResp.json();
                    if (advice && advice.status === 'success' && advice.dea != null && advice.dea_prev != null) {
                        const deaUp = Number(advice.dea) >= Number(advice.dea_prev);
                        initialTradeMode = deaUp ? 'amount' : 'shares';
                        if (tradeModeHint) {
                            tradeModeHint.textContent = deaUp
                                ? 'MACD：DEA 趋势向上，推荐「固定金额」'
                                : 'MACD：DEA 趋势向下，推荐「固定股数」';
                        }
                    }
                } catch (e) {
                    console.warn('获取MACD建议失败，交易模式默认固定金额:', e);
                }
            }
            setGridTradeMode(initialTradeMode);

            // 显示对话框
            const dialog = document.getElementById('gridConfigDialog');
            dialog.classList.remove('hidden');

            // ⭐ 立即恢复checkbox的正确状态（防止点击时的状态切换）
            const checkbox = document.querySelector(`.holding-checkbox[data-stock-code="${normalizedCode}"]`);
            if (checkbox) {
                const hasActiveGrid = gridTradingStatus[normalizedCode]?.status === 'active';
                checkbox.checked = hasActiveGrid;
            }

            // ⭐ 绑定按钮事件（优雅方式：先移除旧监听器，再添加新监听器）
            const confirmBtn = document.getElementById('gridDialogConfirmBtn');
            const cancelBtn = document.getElementById('gridDialogCancelBtn');
            const detailBtn = document.getElementById('gridDialogDetailBtn');

            // 1. 移除旧的事件监听器（如果存在）
            if (gridConfirmHandler) {
                confirmBtn.removeEventListener('click', gridConfirmHandler);
            }
            if (gridCancelHandler) {
                cancelBtn.removeEventListener('click', gridCancelHandler);
            }

            // 2. 根据是否有active session来创建确认按钮的处理函数
            if (hasActiveSession) {
                // 有active session，按钮显示"停止网格交易"
                confirmBtn.textContent = '停止网格交易';
                confirmBtn.classList.remove('bg-blue-600', 'hover:bg-blue-700');
                confirmBtn.classList.add('bg-red-600', 'hover:bg-red-700');
                if (detailBtn) {
                    detailBtn.classList.remove('hidden');
                    detailBtn.onclick = () => showGridDetailDialog(normalizedCode);
                }

                // 创建命名函数用于停止网格
                gridConfirmHandler = async () => {
                    // ⭐ 使用新的灵活API，支持通过session_id停止
                    await stopGridSessionById(activeSessionId, normalizedCode);

                    dialog.classList.add('hidden');
                    fetchHoldings(); // 立即刷新持仓数据
                };
            } else {
                // 没有active session，按钮显示"启动网格交易"
                confirmBtn.textContent = '启动网格交易';
                confirmBtn.classList.remove('bg-red-600', 'hover:bg-red-700');
                confirmBtn.classList.add('bg-blue-600', 'hover:bg-blue-700');
                if (detailBtn) {
                    detailBtn.classList.add('hidden');
                    detailBtn.onclick = null;
                }

                // 创建命名函数用于启动网格
                gridConfirmHandler = async () => {
                    // ⭐ 从输入框读取用户输入的中心价格（允许用户手动修改）
                    const userInputPrice = parseFloat(document.getElementById('gridCenterPriceInput').value);
                    await startGridSession(normalizedCode, userInputPrice);
                };
            }

            // 3. 创建取消按钮的处理函数
            gridCancelHandler = () => {
                dialog.classList.add('hidden');

                // ⭐ 立即恢复checkbox的正确状态（避免刷新延迟导致的状态不一致）
                const checkbox = document.querySelector(`.holding-checkbox[data-stock-code="${normalizedCode}"]`);
                if (checkbox) {
                    const hasActiveGrid = gridTradingStatus[normalizedCode]?.status === 'active';
                    checkbox.checked = hasActiveGrid;
                }

                // 刷新持仓数据以确保所有状态同步
                fetchHoldings();
            };

            // 4. 添加新的事件监听器
            confirmBtn.addEventListener('click', gridConfirmHandler);
            cancelBtn.addEventListener('click', gridCancelHandler);

        } catch (error) {
            // 隐藏loading覆盖层
            if (loadingOverlay) {
                loadingOverlay.classList.add('hidden');
            }

            console.error('显示网格配置对话框失败:', error);
            showMessage('显示配置对话框失败: ' + error.message, 'error');
            // 刷新持仓数据以确保状态一致
            fetchHoldings();
        }
    }

    // ⭐ 网格交易模式（固定金额/固定股数）当前选择，供 startGridSession 读取
    let gridSelectedTradeMode = 'amount';

    /**
     * 更新交易模式按钮样式并显示/隐藏固定股数输入框
     * @param {string} mode - 'amount'(固定金额) | 'shares'(固定股数)
     */
    function setGridTradeMode(mode) {
        gridSelectedTradeMode = (mode === 'shares') ? 'shares' : 'amount';
        const amountBtn = document.getElementById('gridTradeModeAmountBtn');
        const sharesBtn = document.getElementById('gridTradeModeSharesBtn');
        const fixedRow = document.getElementById('gridFixedVolumeRow');
        const baseCls = 'grid-trade-mode-btn flex-1 px-3 py-2 rounded border text-sm font-medium transition-colors ';
        const activeCls = 'bg-blue-600 text-white border-blue-600';
        const inactiveCls = 'bg-white text-gray-600 border-gray-300 hover:border-blue-400';
        if (amountBtn) amountBtn.className = baseCls + (gridSelectedTradeMode === 'amount' ? activeCls : inactiveCls);
        if (sharesBtn) sharesBtn.className = baseCls + (gridSelectedTradeMode === 'shares' ? activeCls : inactiveCls);
        if (fixedRow) fixedRow.classList.toggle('hidden', gridSelectedTradeMode !== 'shares');
    }

    /**
     * 更新网格交易checkbox样式和状态（优化版：简化逻辑）
     * @param {string} stockCode - 股票代码
     * @param {string} status - 状态: 'active'(绿色), 'paused'(黄色), 'stopped'(红色), 'none'(默认)
     */
    function updateGridCheckboxStyle(stockCode, status) {
        const normalizedCode = normalizeStockCode(stockCode);
        if (!normalizedCode) return;
        const checkbox = document.querySelector(`.holding-checkbox[data-stock-code="${normalizedCode}"]`);
        if (!checkbox) return;

        // 移除所有状态类
        checkbox.classList.remove('grid-active', 'grid-paused', 'grid-stopped');

        // 根据状态添加类和样式，并同步checked属性
        switch(status) {
            case 'active':
                checkbox.classList.add('grid-active');
                checkbox.checked = true;  // ⭐ 同步checked状态
                break;
            case 'paused':
                checkbox.classList.add('grid-paused');
                checkbox.checked = true;  // ⭐ 暂停状态也保持勾选
                break;
            case 'stopped':
                checkbox.classList.add('grid-stopped');
                checkbox.checked = false;  // ⭐ 停止后取消勾选
                break;
            default:
                // 默认状态
                checkbox.checked = false;  // ⭐ 无会话时取消勾选
        }
    }

    // ============ 加载风险模板 ============
    async function loadRiskTemplates() {
        try {
            const response = await apiFetch('/api/grid/risk-templates');
            const data = await response.json();

            if (data.success) {
                riskTemplates = data.templates;
                console.log('✅ 风险模板加载成功', riskTemplates);
            } else {
                console.error('❌ 风险模板加载失败:', data.error);
            }
        } catch (error) {
            console.error('❌ 加载风险模板异常:', error);
        }
    }

    // ============ 风险等级切换时自动填充参数 ============
    function applyRiskTemplate() {
        const riskLevel = document.getElementById('riskLevel').value;
        const template = riskTemplates[riskLevel];

        if (!template) {
            console.warn('模板不存在:', riskLevel);
            return;
        }

        console.log('应用风险模板:', riskLevel, template);

        // 自动填充表单参数 (小数转百分比)
        document.getElementById('gridPriceInterval').value = (template.price_interval * 100).toFixed(1);
        document.getElementById('gridPositionRatio').value = (template.position_ratio * 100).toFixed(0);
        document.getElementById('gridCallbackRatio').value = (template.callback_ratio * 100).toFixed(2);
        document.getElementById('gridMaxDeviation').value = (template.max_deviation * 100).toFixed(0);
        document.getElementById('gridTargetProfit').value = (template.target_profit * 100).toFixed(0);
        document.getElementById('gridStopLoss').value = (template.stop_loss * 100).toFixed(0);
        document.getElementById('gridDurationDays').value = template.duration_days;

        // 更新风险描述
        const descriptions = {
            'aggressive': '🚀 适合高波动成长股,档位密集(3%),容忍大回撤(-15%),追求高收益(+15%)',
            'moderate': '⚖️ 适合主流蓝筹股,平衡风险收益,默认推荐策略',
            'conservative': '🛡️ 适合低波动指数或大盘股,档位稀疏(8%),快速止损(-8%),稳健盈利(+8%)'
        };
        document.getElementById('riskDescription').textContent = descriptions[riskLevel] || template.description;

        // 视觉反馈动画
        const selector = document.querySelector('.risk-level-selector');
        selector.classList.add('pulsing');
        setTimeout(() => selector.classList.remove('pulsing'), 500);
    }

    /**
     * 启动网格交易会话
     * @param {string} stockCode - 股票代码
     * @param {number} centerPrice - 中心价格
     */
    async function startGridSession(stockCode, centerPrice) {
        const normalizedCode = normalizeStockCode(stockCode);
        if (!normalizedCode) {
            showMessage('股票代码无效', 'error');
            return;
        }
        try {
            // 收集配置参数(转换百分比为小数)
            const config = {
                risk_level: document.getElementById('riskLevel').value,  // ⚠️ 新增风险等级
                price_interval: parseFloat(document.getElementById('gridPriceInterval').value) / 100,
                position_ratio: parseFloat(document.getElementById('gridPositionRatio').value) / 100,
                callback_ratio: parseFloat(document.getElementById('gridCallbackRatio').value) / 100,
                trade_mode: gridSelectedTradeMode,  // ⭐ 交易模式：amount(固定金额)/shares(固定股数)
                fixed_volume: gridSelectedTradeMode === 'shares'
                    ? (parseInt(document.getElementById('gridFixedVolume').value) || 0)
                    : 0,
                max_investment: parseFloat(document.getElementById('gridMaxInvestment').value),
                max_deviation: parseFloat(document.getElementById('gridMaxDeviation').value) / 100,
                target_profit: parseFloat(document.getElementById('gridTargetProfit').value) / 100,
                stop_loss: parseFloat(document.getElementById('gridStopLoss').value) / 100  // ⭐ 前端也用负数，直接除以100
            };

            const durationDays = parseInt(document.getElementById('gridDurationDays').value);

            // 验证参数
            if (config.price_interval <= 0 || config.price_interval > 0.2) {
                showMessage('网格价格间隔必须在0.01%-20%之间', 'error');
                return;
            }
            if (config.position_ratio <= 0 || config.position_ratio > 1) {
                showMessage('每档交易比例必须在1%-100%之间', 'error');
                return;
            }
            // ⭐ 固定股数模式校验：≥100 且为100整数倍
            if (config.trade_mode === 'shares') {
                if (!config.fixed_volume || config.fixed_volume < 100 || config.fixed_volume % 100 !== 0) {
                    showMessage('固定股数必须≥100且为100的整数倍', 'error');
                    return;
                }
            }
            if (config.callback_ratio < 0.001 || config.callback_ratio > 0.1) {
                showMessage('回调触发比例必须在0.1%-10%之间', 'error');
                return;
            }
            if (config.max_investment < 0) {
                showMessage('最大追加投入不能为负数', 'error');
                return;
            }
            if (durationDays < 1 || durationDays > 365) {
                showMessage('运行时长必须在1-365天之间', 'error');
                return;
            }

            // ⭐ 价格验证：支持使用成本价作为后备
            console.log(`价格验证 - 中心价格: ${centerPrice}, 类型: ${typeof centerPrice}`);

            if (!centerPrice || centerPrice <= 0) {
                console.error('价格验证失败:', { centerPrice, stockCode });
                showMessage('无法获取有效价格（当前价和成本价都不可用），请在交易时间或确保有持仓成本价后重试，或者手动输入中心价格', 'error');
                return;
            }

            console.log(`✅ 启动网格交易 - 股票: ${normalizedCode}, 中心价格: ¥${centerPrice.toFixed(2)}`);

            const response = await apiFetch(`${API_BASE_URL}/api/grid/start`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    ...(elements.apiToken?.value.trim() ? { 'X-API-Token': elements.apiToken.value.trim() } : {})
                },
                body: JSON.stringify({
                    stock_code: normalizedCode,
                    center_price: centerPrice,
                    duration_days: durationDays,
                    config: config
                })
            });

            const result = await response.json();

            if (!response.ok) {
                throw new Error(result.error || '启动网格交易失败');
            }

            // ⚠️ 新增: 显示风险等级信息
            const riskNames = {
                'aggressive': '激进型',
                'moderate': '稳健型',
                'conservative': '保守型'
            };
            showMessage(`✅ ${result.message || '网格交易启动成功'}\n会话ID: ${result.session_id}\n风险等级: ${riskNames[result.risk_level] || result.risk_level}`, 'success');

            // 关闭对话框
            document.getElementById('gridConfigDialog').classList.add('hidden');

            // ⭐ 立即更新checkbox状态（使用独立API，不依赖持仓刷新）
            await updateSingleGridCheckboxStatus(normalizedCode);

            // 刷新持仓数据（确保所有数据一致）
            await fetchHoldings();

        } catch (error) {
            console.error('启动网格交易失败:', error);
            showMessage('启动网格交易失败: ' + error.message, 'error');

            // 刷新持仓数据以确保状态一致
            await fetchHoldings();
        }
    }

    function formatGridMoney(value) {
        const num = Number(value || 0);
        const sign = num > 0 ? '+' : '';
        return `${sign}${num.toFixed(2)}元`;
    }

    function formatGridPercent(value, alreadyPercent = false) {
        const num = Number(value || 0);
        const percent = alreadyPercent ? num : num * 100;
        const sign = percent > 0 ? '+' : '';
        return `${sign}${percent.toFixed(2)}%`;
    }

    function formatGridNumber(value, digits = 2) {
        const num = Number(value || 0);
        return num.toFixed(digits);
    }

    function setGridPnlClass(element, value) {
        if (!element) return;
        element.classList.remove('text-red-600', 'text-green-600', 'text-gray-900');
        const num = Number(value || 0);
        if (num > 0) {
            element.classList.add('text-red-600');
        } else if (num < 0) {
            element.classList.add('text-green-600');
        } else {
            element.classList.add('text-gray-900');
        }
    }

    function getGridSessionByStock(sessions, stockCode) {
        const normalizedCode = normalizeStockCode(stockCode);
        return (sessions || []).find(session =>
            normalizeStockCode(session.stock_code) === normalizedCode &&
            String(session.status || '').toLowerCase() === 'active'
        ) || (sessions || []).find(session => normalizeStockCode(session.stock_code) === normalizedCode);
    }

    async function fetchGridDetailData(stockCode) {
        const normalizedCode = normalizeStockCode(stockCode);
        const sessionsResponse = await apiFetch(`${API_BASE_URL}/api/grid/sessions`);
        if (!sessionsResponse.ok) {
            throw new Error('获取网格会话列表失败');
        }
        const sessionsData = await sessionsResponse.json();
        if (!sessionsData.success || !Array.isArray(sessionsData.sessions)) {
            throw new Error(sessionsData.error || '网格会话数据格式错误');
        }

        const session = getGridSessionByStock(sessionsData.sessions, normalizedCode);
        if (!session) {
            throw new Error('未找到该股票的网格会话');
        }

        const sessionId = session.session_id || session.id;
        const tradesResponse = await apiFetch(`${API_BASE_URL}/api/grid/trades/${sessionId}?limit=20&offset=0`);
        if (!tradesResponse.ok) {
            throw new Error('获取网格交易记录失败');
        }
        const tradesData = await tradesResponse.json();
        if (!tradesData.success) {
            throw new Error(tradesData.error || '网格交易记录数据格式错误');
        }

        return {
            session,
            trades: Array.isArray(tradesData.trades) ? tradesData.trades : [],
            totalCount: Number(tradesData.total_count || 0)
        };
    }

    function renderGridDetail(data) {
        const session = data.session || {};
        const snapshot = session.pnl_snapshot || {};
        const statusNames = {
            active: '运行中',
            stopping: '停止中',
            stopped: '已停止',
            paused: '已暂停'
        };
        const status = String(session.status || 'active').toLowerCase();

        document.getElementById('gridDetailStockCode').textContent = session.stock_code || '--';
        document.getElementById('gridDetailStatus').textContent = statusNames[status] || session.status || '--';

        const totalPnl = Number(snapshot.total_pnl ?? session.grid_profit ?? 0);
        const realizedPnl = Number(snapshot.realized_pnl ?? 0);
        const unrealizedPnl = Number(snapshot.unrealized_pnl ?? 0);
        const profitRatio = Number(snapshot.profit_ratio ?? session.profit_ratio ?? 0);
        const currentInvestment = Number(session.current_investment || 0);
        const maxInvestment = Number(session.max_investment || snapshot.denominator || 0);
        const investmentRatio = maxInvestment > 0 ? currentInvestment / maxInvestment : 0;

        const totalPnlEl = document.getElementById('gridDetailTotalPnl');
        const realizedEl = document.getElementById('gridDetailRealizedPnl');
        const unrealizedEl = document.getElementById('gridDetailUnrealizedPnl');
        totalPnlEl.textContent = formatGridMoney(totalPnl);
        realizedEl.textContent = formatGridMoney(realizedPnl);
        unrealizedEl.textContent = formatGridMoney(unrealizedPnl);
        setGridPnlClass(totalPnlEl, totalPnl);
        setGridPnlClass(realizedEl, realizedPnl);
        setGridPnlClass(unrealizedEl, unrealizedPnl);

        const ratioEl = document.getElementById('gridDetailProfitRatio');
        ratioEl.textContent = `盈亏率 ${formatGridPercent(profitRatio)}`;
        setGridPnlClass(ratioEl, profitRatio);
        if (snapshot.pnl_status === 'pending_external_reconciliation') {
            totalPnlEl.textContent = '待对账';
            realizedEl.textContent = '待对账';
            ratioEl.textContent = '外部清仓盈亏待对账';
            [totalPnlEl, realizedEl, ratioEl].forEach(el => el.classList.remove('profit', 'loss'));
        }

        document.getElementById('gridDetailOpenVolume').textContent =
            `未平网格 ${Number(snapshot.open_volume || 0).toFixed(0)} 股`;
        document.getElementById('gridDetailInvestment').textContent =
            `${currentInvestment.toFixed(0)} / ${maxInvestment.toFixed(0)}元`;
        document.getElementById('gridDetailInvestmentRatio').textContent =
            `使用率 ${formatGridPercent(investmentRatio)}`;
        document.getElementById('gridDetailTradeCount').textContent =
            `${session.trade_count || 0}次（买${session.buy_count || 0}/卖${session.sell_count || 0}）`;
        document.getElementById('gridDetailCenterPrice').textContent =
            `初始 ${formatGridNumber(session.center_price)} / 当前 ${formatGridNumber(session.current_center_price)}`;

        const methodEl = document.getElementById('gridDetailMethod');
        const methodName = snapshot.method === 'ledger_true_pnl'
            ? '真实账本'
            : snapshot.method === 'memory_true_pnl'
                ? '内存真实盈亏'
                : '兼容降级';
        methodEl.textContent = snapshot.pnl_status === 'pending_external_reconciliation'
            ? `外部退出 ${snapshot.external_exit_volume || 0} 股 · 盈亏待对账`
            : `${methodName}${snapshot.is_degraded ? ' · 降级' : ''}`;
        methodEl.className = `grid-detail-method${snapshot.is_degraded ? ' degraded' : ''}`;

        document.getElementById('gridDetailTradeTotal').textContent =
            `共 ${data.totalCount || data.trades.length} 条，显示最近 ${data.trades.length} 条`;

        const tbody = document.getElementById('gridDetailTradesBody');
        if (!data.trades.length) {
            tbody.innerHTML = `
                <tr>
                    <td class="px-3 py-6 text-center text-gray-500" colspan="7">暂无网格交易记录</td>
                </tr>
            `;
            return;
        }

        tbody.innerHTML = data.trades.map(trade => {
            const side = String(trade.trade_type || '').toUpperCase();
            const sideClass = side === 'BUY' ? 'text-red-600' : 'text-green-600';
            const sideText = side === 'BUY' ? '买入' : side === 'SELL' ? '卖出' : (side || '--');
            const timeText = trade.trade_time ? String(trade.trade_time).replace('T', ' ').slice(0, 19) : '--';
            return `
                <tr class="hover:bg-gray-50">
                    <td class="px-3 py-2 text-gray-700">${escapeHtml(timeText)}</td>
                    <td class="px-3 py-2 font-medium ${sideClass}">${escapeHtml(sideText)}</td>
                    <td class="px-3 py-2 text-right">${formatGridNumber(trade.trigger_price)}</td>
                    <td class="px-3 py-2 text-right">${Number(trade.volume || 0).toFixed(0)}</td>
                    <td class="px-3 py-2 text-right">${formatGridNumber(trade.amount)}</td>
                    <td class="px-3 py-2 text-right">${formatGridNumber(trade.grid_level)}</td>
                    <td class="px-3 py-2 text-gray-500">${escapeHtml(trade.trade_id || '--')}</td>
                </tr>
            `;
        }).join('');
    }

    async function showGridDetailDialog(stockCode) {
        const normalizedCode = normalizeStockCode(stockCode);
        if (!normalizedCode) {
            showMessage('股票代码无效', 'error');
            return;
        }

        gridDetailLastStockCode = normalizedCode;
        const dialog = document.getElementById('gridDetailDialog');
        const loading = document.getElementById('gridDetailLoading');
        const content = document.getElementById('gridDetailContent');
        dialog.classList.remove('hidden');
        loading.classList.remove('hidden');
        content.classList.add('hidden');

        try {
            const detailData = await fetchGridDetailData(normalizedCode);
            renderGridDetail(detailData);
            loading.classList.add('hidden');
            content.classList.remove('hidden');
        } catch (error) {
            console.error('加载网格详情失败:', error);
            loading.classList.add('hidden');
            content.classList.remove('hidden');
            showMessage('加载网格详情失败: ' + error.message, 'error');
        }
    }

    function hideGridDetailDialog() {
        document.getElementById('gridDetailDialog').classList.add('hidden');
    }

    /**
     * 停止指定ID的网格交易会话
     * @param {number} sessionId - 会话ID
     * @param {string} stockCode - 股票代码
     */
    async function stopGridSessionById(sessionId, stockCode) {
        const normalizedCode = normalizeStockCode(stockCode);
        try {
            // 调用停止API
            const response = await apiFetch(`${API_BASE_URL}/api/grid/stop/${sessionId}`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    ...(elements.apiToken?.value.trim() ? { 'X-API-Token': elements.apiToken.value.trim() } : {})
                }
            });

            if (!response.ok) {
                const errorData = await response.json();
                throw new Error(errorData.error || '停止网格交易失败');
            }

            const result = await response.json();
            showMessage(`网格交易已停止 (会话ID: ${sessionId})`, 'success');

            // 关闭对话框
            document.getElementById('gridConfigDialog').classList.add('hidden');

            // ⭐ 立即更新checkbox状态（使用独立API，不依赖持仓刷新）
            await updateSingleGridCheckboxStatus(normalizedCode);

            // ⭐ 延迟1秒后刷新持仓数据（给后端时间更新数据库）
            setTimeout(async () => {
                await fetchHoldings();
            }, 1000);

        } catch (error) {
            console.error('停止网格交易失败:', error);
            showMessage('停止网格交易失败: ' + error.message, 'error');
            // 刷新持仓数据并同步网格交易状态（确保checkbox与后端状态一致）
            await fetchHoldings();
            await updateAllGridTradingStatus();
        }
    }

    async function stopGridSession(stockCode) {
        const normalizedCode = normalizeStockCode(stockCode);
        if (!normalizedCode) {
            showMessage('股票代码无效', 'error');
            return;
        }
        try {
            // 先获取该股票的会话ID
            const sessionsResponse = await apiFetch(`${API_BASE_URL}/api/grid/sessions`);
            if (!sessionsResponse.ok) {
                throw new Error('获取网格会话列表失败');
            }

            const sessionsData = await sessionsResponse.json();
            if (!sessionsData.success || !Array.isArray(sessionsData.sessions)) {
                throw new Error('网格会话数据格式错误');
            }

            // 查找该股票的运行中会话
            const session = sessionsData.sessions.find(s => normalizeStockCode(s.stock_code) === normalizedCode && s.status === 'active');
            if (!session) {
                showMessage('未找到该股票的运行中网格会话', 'warning');
                // 刷新持仓数据以同步状态
                await fetchHoldings();
                return;
            }

            // 调用stopGridSessionById
            await stopGridSessionById(session.session_id, normalizedCode);

        } catch (error) {
            console.error('停止网格交易失败:', error);
            showMessage('停止网格交易失败: ' + error.message, 'error');
            // 刷新持仓数据并同步网格交易状态（确保checkbox与后端状态一致）
            await fetchHoldings();
            await updateAllGridTradingStatus();
        }
    }

    /**
     * 更新所有网格交易状态（使用批量sessions接口）
     * 定期从服务器获取最新状态并更新UI
     * ⭐ 优化点：checkbox状态与持仓数据完全解耦，独立更新
     */
    async function updateAllGridTradingStatus() {
        try {
            // ⭐ 获取所有持仓股票的checkbox元素
            const checkboxes = elements.holdingsTableBody.querySelectorAll('.holding-checkbox');
            if (checkboxes.length === 0) {
                console.log('[Grid] 没有持仓股票，跳过checkbox状态更新');
                return;
            }

            // ✅ 使用批量接口获取会话列表
            const sessionsResponse = await apiFetch(`${API_BASE_URL}/api/grid/sessions`);
            if (!sessionsResponse.ok) {
                console.warn('[Grid] 获取网格会话列表失败');
                return;
            }

            const sessionsData = await sessionsResponse.json();
            if (!sessionsData.success) {
                console.warn('[Grid] 获取网格会话列表失败', sessionsData.error);
                return;
            }

            const sessions = Array.isArray(sessionsData.sessions) ? sessionsData.sessions : [];
            const sessionsByStock = new Map();
            sessions.forEach(session => {
                if (session && session.stock_code) {
                    const code = normalizeStockCode(session.stock_code);
                    if (code) {
                        const existing = sessionsByStock.get(code);
                        if (!existing) {
                            sessionsByStock.set(code, session);
                        } else if (getSessionPriority(session.status) > getSessionPriority(existing.status)) {
                            sessionsByStock.set(code, session);
                        }
                    }
                }
            });

            // 先清除所有本地状态（准备全量更新）
            const previousStates = {...gridTradingStatus};
            const currentStates = {};

            // ✅ 基于批量结果更新checkbox状态
            for (const checkbox of checkboxes) {
                const stockCode = normalizeStockCode(checkbox.dataset.stockCode);
                if (!stockCode) continue;

                const session = sessionsByStock.get(stockCode);
                if (session) {
                    const status = (session.status || 'active').toLowerCase();
                    gridTradingStatus[stockCode] = {
                        sessionId: session.session_id ?? session.sessionId ?? session.id,
                        status,
                        enabled: session.enabled !== false,
                        config: session.config,
                        lastUpdate: Date.now()
                    };
                    currentStates[stockCode] = true;
                    updateGridCheckboxStyle(stockCode, status);
                } else {
                    currentStates[stockCode] = false;
                    if (previousStates[stockCode]) {
                        updateGridCheckboxStyle(stockCode, 'none');
                        delete gridTradingStatus[stockCode];
                    }
                }
            }

            // 检查是否有本地状态但当前没有的（说明session已停止）
            Object.keys(previousStates).forEach(stockCode => {
                if (!currentStates[stockCode]) {
                    delete gridTradingStatus[stockCode];
                }
            });

            console.log(`[Grid] checkbox状态已更新，共查询${checkboxes.length}只股票`);

        } catch (error) {
            console.error('更新网格交易状态失败:', error);
        }
    }

    /**
     * 更新单个股票的checkbox状态（用于启动/停止后立即更新）
     * @param {string} stockCode - 股票代码
     */
    async function updateSingleGridCheckboxStatus(stockCode) {
        const normalizedCode = normalizeStockCode(stockCode);
        if (!normalizedCode) return;
        try {
            const response = await apiFetch(`${API_BASE_URL}/api/grid/checkbox-state/${normalizedCode}`);
            if (!response.ok) {
                console.warn(`获取${normalizedCode}的checkbox状态失败`);
                return;
            }

            const data = await response.json();
            if (!data.success) {
                console.warn(`获取${normalizedCode}的checkbox状态失败:`, data.error);
                return;
            }

            // 更新本地状态
            if (data.active) {
                gridTradingStatus[normalizedCode] = {
                    sessionId: data.session_id,
                    status: 'active',
                    enabled: true,
                    lastUpdate: Date.now()
                };
                updateGridCheckboxStyle(normalizedCode, 'active');
            } else {
                delete gridTradingStatus[normalizedCode];
                updateGridCheckboxStyle(normalizedCode, 'none');
            }

            // 更新版本号
            localStorage.setItem('gridCheckboxVersion', data.version);

            console.log(`[Grid] ${normalizedCode} checkbox状态已更新: ${data.active ? 'active' : 'inactive'}`);

        } catch (error) {
            console.error(`更新${normalizedCode}的checkbox状态失败:`, error);
        }
    }

    // ======================= 网格模板管理功能已移除 =======================

    // ======================= 网格Tooltip功能 =======================

    function placeGridTooltip(event, tooltip) {
        const margin = 8;
        const trigger = event.currentTarget || event.target;
        const rect = trigger.getBoundingClientRect();

        tooltip.style.visibility = 'hidden';
        tooltip.style.display = 'block';
        tooltip.style.left = '0px';
        tooltip.style.top = '0px';
        tooltip.classList.remove('above');

        const tooltipRect = tooltip.getBoundingClientRect();
        const tooltipWidth = Math.min(tooltipRect.width, window.innerWidth - margin * 2);
        const tooltipHeight = Math.min(tooltipRect.height, window.innerHeight - margin * 2);

        let left = rect.left;
        if (left + tooltipWidth + margin > window.innerWidth) {
            left = window.innerWidth - tooltipWidth - margin;
        }
        left = Math.max(margin, left);

        let top = rect.bottom + margin;
        let isAbove = false;
        if (top + tooltipHeight + margin > window.innerHeight) {
            top = rect.top - tooltipHeight - margin;
            isAbove = true;
        }
        if (top < margin) {
            top = Math.max(margin, Math.min(rect.bottom + margin, window.innerHeight - tooltipHeight - margin));
            isAbove = false;
        }

        const triggerCenter = rect.left + rect.width / 2;
        const arrowLeft = Math.max(14, Math.min(triggerCenter - left - 8, tooltipWidth - 22));

        tooltip.style.left = `${left}px`;
        tooltip.style.top = `${top}px`;
        tooltip.style.setProperty('--tooltip-arrow-left', `${arrowLeft}px`);
        tooltip.classList.toggle('above', isAbove);
        tooltip.style.visibility = 'visible';
    }

    // ============ 显示Tooltip ============
    async function showGridTooltip(event, stockCode) {
        const normalizedCode = normalizeStockCode(stockCode);
        if (!normalizedCode) return;
        const tooltip = document.getElementById('gridTooltip');
        if (!tooltip) return;

        // 检查缓存
        const cached = tooltipDataCache[normalizedCode];
        const now = Date.now();

        if (cached && (now - cached.timestamp < TOOLTIP_CACHE_TIME)) {
            // 使用缓存数据
            updateTooltipContent(cached.data);
        } else {
            // 请求新数据
            try {
                const response = await apiFetch(`${API_BASE_URL}/api/grid/session/${normalizedCode}`);
                const data = await response.json();

                if (!data.success || !data.has_session) {
                    return;  // 无会话,不显示tooltip
                }

                // 缓存数据
                tooltipDataCache[normalizedCode] = {
                    data: data,
                    timestamp: now
                };

                updateTooltipContent(data);
            } catch (error) {
                console.error('加载Tooltip数据失败:', error);
                return;
            }
        }

        placeGridTooltip(event, tooltip);
    }

    // ============ 更新Tooltip内容 ============
    function updateTooltipContent(data) {
        const stats = data.stats || {};
        const snapshot = stats.pnl_snapshot || {};
        const config = data.config || {};

        // 风险等级徽章
        const riskLevel = data.risk_level || 'moderate';
        const riskNames = {
            'aggressive': '激进型',
            'moderate': '稳健型',
            'conservative': '保守型'
        };

        const badgeElement = document.getElementById('tooltipRiskLevel');
        badgeElement.textContent = riskNames[riskLevel] || riskNames.moderate;
        badgeElement.className = `tooltip-risk-badge ${riskLevel}`;

        // 股票代码
        document.getElementById('tooltipStockCode').textContent =
            data.stock_code || config.stock_code || snapshot.stock_code || '未知';

        // 运行时长
        if (stats.start_time) {
            const duration = calculateDuration(stats.start_time, new Date());
            document.getElementById('tooltipDuration').textContent = duration;
        } else {
            document.getElementById('tooltipDuration').textContent = '计算中...';
        }

        // 网格盈亏
        if (data.stats) {
            const profitRatio = Number(snapshot.profit_ratio ?? stats.profit_ratio ?? 0);
            const profitElement = document.getElementById('tooltipProfit');
            profitElement.textContent = formatGridPercent(profitRatio);
            profitElement.className = profitRatio >= 0 ? 'tooltip-value profit' : 'tooltip-value loss';

            const breakdown = document.getElementById('tooltipPnlBreakdown');
            if (breakdown) {
                const realized = Number(snapshot.realized_pnl ?? 0);
                const unrealized = Number(snapshot.unrealized_pnl ?? 0);
                breakdown.textContent = `${formatGridMoney(realized)} / ${formatGridMoney(unrealized)}`;
                breakdown.className = (realized + unrealized) >= 0 ? 'tooltip-value profit' : 'tooltip-value loss';
            }
            if (snapshot.pnl_status === 'pending_external_reconciliation') {
                profitElement.textContent = '外部清仓待对账';
                profitElement.className = 'tooltip-value';
                if (breakdown) breakdown.textContent = '待对账';
            }
        }

        // 交易次数
        if (data.stats) {
            const buyCount = stats.buy_count || 0;
            const sellCount = stats.sell_count || 0;
            const total = stats.trade_count || (buyCount + sellCount);
            document.getElementById('tooltipTrades').textContent = `${total}次 (买${buyCount}/卖${sellCount})`;
        }

        // 资金使用
        if (data.stats && data.config) {
            const used = Number(stats.current_investment || 0);
            const max = Number(config.max_investment || stats.max_investment || snapshot.denominator || 0);
            const budget = stats.buy_budget;
            document.getElementById('tooltipInvestment').title = budget?.blocked
                ? '买入预算不足：剩余 ' + Number(budget.remaining).toFixed(2)
                    + ' 元，所需 ' + Number(budget.required_amount).toFixed(2) + ' 元'
                : '';
            if (max > 0) {
                const percent = Math.round((used / max) * 100);
                document.getElementById('tooltipInvestment').textContent = `${percent}% (${used.toFixed(0)}/${max.toFixed(0)}元)`;
            } else {
                document.getElementById('tooltipInvestment').textContent = `-- (${used.toFixed(0)}/--元)`;
            }
        }

        // 中心价偏离
        if (data.stats) {
            const signedDeviation = Number(stats.center_deviation_ratio ?? 0);
            const deviation = Number(stats.deviation_ratio ?? Math.abs(signedDeviation));
            const deviationElement = document.getElementById('tooltipDeviation');
            const direction = signedDeviation > 0 ? '上移' : signedDeviation < 0 ? '下移' : '';
            deviationElement.textContent = `${formatGridPercent(deviation)}${direction ? `（${direction}）` : ''}`;

            // 根据偏离度设置颜色
            const maxDeviation = Number(config.max_deviation || 0.10);
            if (deviation >= maxDeviation) {
                deviationElement.className = 'tooltip-value warning';
            } else {
                deviationElement.className = 'tooltip-value';
            }
        }
    }

    // ============ 隐藏Tooltip ============
    function hideGridTooltip() {
        document.getElementById('gridTooltip').style.display = 'none';
    }

    // ============ 辅助函数 ============
    function calculateDuration(startTime, currentTime) {
        const diff = currentTime - new Date(startTime);
        if (!Number.isFinite(diff) || diff < 0) {
            return '0天0小时';
        }
        const days = Math.floor(diff / (1000 * 60 * 60 * 24));
        const hours = Math.floor((diff % (1000 * 60 * 60 * 24)) / (1000 * 60 * 60));
        return `${days}天${hours}小时`;
    }

    function calculateDeviation(centerPrice, currentPrice) {
        if (!centerPrice || centerPrice === 0) return 0;
        return ((currentPrice - centerPrice) / centerPrice) * 100;
    }

    // 定时清空缓存(可选)
    setInterval(() => {
        tooltipDataCache = {};
        console.log('Tooltip缓存已清空');
    }, 60000);  // 每分钟清空一次

    // ======================= 网格Tooltip功能结束 =======================

    // ======================= MACD操盘建议Tooltip =======================
    let adviceCache = {};                    // {code: {data, timestamp}}
    const ADVICE_CACHE_TIME = 300000;        // 5分钟缓存
    let adviceHoverTimer = null;            // hover 防抖定时器
    const ADVICE_HOVER_DELAY = 800;          // 悬停 400ms 后才弹出

    function clearAdviceHoverTimer() {
        if (adviceHoverTimer) {
            clearTimeout(adviceHoverTimer);
            adviceHoverTimer = null;
        }
    }

    function placeAdviceTooltip(event, tooltip) {
        const margin = 8;
        const trigger = event.currentTarget || event.target;
        const rect = trigger.getBoundingClientRect();

        tooltip.style.visibility = 'hidden';
        tooltip.style.display = 'block';
        tooltip.style.left = '0px';
        tooltip.style.top = '0px';

        const tooltipRect = tooltip.getBoundingClientRect();
        const tooltipWidth = Math.min(tooltipRect.width, window.innerWidth - margin * 2);
        const tooltipHeight = Math.min(tooltipRect.height, window.innerHeight - margin * 2);

        let left = rect.left;
        if (left + tooltipWidth + margin > window.innerWidth) {
            left = window.innerWidth - tooltipWidth - margin;
        }
        left = Math.max(margin, left);

        let top = rect.bottom + margin;
        if (top + tooltipHeight + margin > window.innerHeight) {
            top = rect.top - tooltipHeight - margin;
        }
        if (top < margin) {
            top = Math.max(margin, Math.min(rect.bottom + margin, window.innerHeight - tooltipHeight - margin));
        }

        tooltip.style.left = `${left}px`;
        tooltip.style.top = `${top}px`;
        tooltip.style.visibility = 'visible';
    }

    async function showAdviceTooltip(event, code) {
        if (!code) return;
        const tooltip = document.getElementById('adviceTooltip');
        if (!tooltip) return;

        // 清除之前的定时器，避免重复弹出
        clearAdviceHoverTimer();

        // 统一延时：无论缓存命中还是首次请求，都延迟指定时间后再弹出
        const now = Date.now();
        const cached = adviceCache[code];
        const hitCache = cached && (now - cached.timestamp < ADVICE_CACHE_TIME);

        adviceHoverTimer = setTimeout(() => {
            if (hitCache) {
                renderAdviceTooltip(tooltip, event, code, cached.data);
            } else {
                apiRequest(`${API_ENDPOINTS.getMacdAdvice}?code=${encodeURIComponent(code)}`)
                    .then(data => {
                        adviceCache[code] = { data, timestamp: Date.now() };
                        renderAdviceTooltip(tooltip, event, code, data);
                    })
                    .catch(error => {
                        console.error('加载操盘建议失败:', error);
                    });
            }
        }, ADVICE_HOVER_DELAY);
    }

    function renderAdviceTooltip(tooltip, event, code, data) {
        if (!data || data.status !== 'success') {
            tooltip.textContent = data?.message || '历史数据暂不可用';
            placeAdviceTooltip(event, tooltip);
            return;
        }

        const difDea = (data.dif !== null && data.dif !== undefined)
            ? `DIF ${escapeHtml(data.dif)} / DEA ${escapeHtml(data.dea)}` : `DEA ${escapeHtml(data.dea)}`;
        // 后端字段均为人类可读文本，逐字段转义防止上游被污染时执行脚本
        tooltip.innerHTML = `
            <div class="advice-header"><span class="advice-trend">${escapeHtml(data.trend || '')}</span><span class="advice-badge">操作建议</span></div>
            <div class="advice-line">底仓：<b>${escapeHtml(data.base_position || '--')}</b>；网格：<b>${escapeHtml(data.grid || '--')}</b></div>
            <div class="advice-meta">${escapeHtml(data.cross || '')}<br>${difDea}｜${escapeHtml(data.history_asof || data.updated || '')}（${escapeHtml(data.code || code)}）${data.history_status === 'cache' ? '｜使用历史缓存，刷新未完成' : ''}</div>
            ${data.series && data.series.length ? `<div class="advice-chart">${renderMacdChartSVG(data.series)}</div>` : ''}
        `;

        placeAdviceTooltip(event, tooltip);
    }

    // 生成 MACD 迷你全景图 SVG(蜡烛+MA34+MACD+底仓/网格区间带)
    function renderMacdChartSVG(series) {
        if (!series || series.length < 2) return '';
        const W = 440, H = 244, padR = 4, plotL = 30;  // plotL 左侧留给图例
        const n = series.length, plotW = W - plotL - padR, slot = plotW / n;
        const bw = Math.max(1.2, slot * 0.6);
        const kTop = 6, kBot = 116, mTop = 126, mBot = 194, mMid = (mTop + mBot) / 2;
        const ribTop = 200, ribH = 18;
        let pMin = Infinity, pMax = -Infinity;
        series.forEach(b => { pMin = Math.min(pMin, b.l); pMax = Math.max(pMax, b.h); [b.ma8, b.ma34].forEach(v => { if (v != null) { pMin = Math.min(pMin, v); pMax = Math.max(pMax, v); } }); });
        const pRange = (pMax - pMin) || 1;
        const py = v => kBot - (v - pMin) / pRange * (kBot - kTop);
        let mAbs = 1e-6;
        series.forEach(b => ['dif','dea','hist'].forEach(k => { if (b[k] != null) mAbs = Math.max(mAbs, Math.abs(b[k])); }));
        const my = v => mMid - (v / mAbs) * ((mBot - mTop) / 2);
        const cx = i => plotL + i * slot + slot / 2;
        const parts = [];
        parts.push(`<line x1="${plotL}" y1="${mMid}" x2="${W-padR}" y2="${mMid}" stroke="#ccc" stroke-width="0.6" stroke-dasharray="3 3"/>`);
        // 蜡烛(红涨绿跌)
        series.forEach((b, i) => {
            const x = cx(i), col = b.c >= b.o ? '#e23c3c' : '#1ba15a';
            parts.push(`<line x1="${x.toFixed(1)}" y1="${py(b.h).toFixed(1)}" x2="${x.toFixed(1)}" y2="${py(b.l).toFixed(1)}" stroke="${col}" stroke-width="0.7"/>`);
            const y1 = py(b.o), y2 = py(b.c), top = Math.min(y1, y2), hgt = Math.max(0.8, Math.abs(y2 - y1));
            parts.push(`<rect x="${(x-bw/2).toFixed(1)}" y="${top.toFixed(1)}" width="${bw.toFixed(1)}" height="${hgt.toFixed(1)}" fill="${col}"/>`);
        });
        // MA34 均线
        let ma = '';
        series.forEach((b, i) => { if (b.ma34 == null) return; ma += (ma ? 'L' : 'M') + cx(i).toFixed(1) + ' ' + py(b.ma34).toFixed(1) + ' '; });
        if (ma) parts.push(`<path d="${ma}" fill="none" stroke="#8b5cf6" stroke-width="1"/>`);
        let ma8 = '';
        series.forEach((b, i) => { if (b.ma8 == null) return; ma8 += (ma8 ? 'L' : 'M') + cx(i).toFixed(1) + ' ' + py(b.ma8).toFixed(1) + ' '; });
        if (ma8) parts.push(`<path d="${ma8}" fill="none" stroke="#0891b2" stroke-width="1"/>`);
        parts.push(`<text x="${plotL+2}" y="${kTop+9}" font-size="8" fill="#8b5cf6">MA34</text>`);
        parts.push(`<text x="${plotL+30}" y="${kTop+9}" font-size="8" fill="#0891b2">MA8</text>`);
        // MACD 柱
        series.forEach((b, i) => {
            if (b.hist == null) return;
            const x = cx(i), y0 = my(0), yv = my(b.hist), top = Math.min(y0, yv), hgt = Math.max(0.6, Math.abs(yv - y0));
            parts.push(`<rect x="${(x-bw/2).toFixed(1)}" y="${top.toFixed(1)}" width="${bw.toFixed(1)}" height="${hgt.toFixed(1)}" fill="${b.hist >= 0 ? '#e23c3c' : '#1ba15a'}"/>`);
        });
        // DIF/DEA 折线
        const linePath = (key, col) => {
            let dd = '';
            series.forEach((b, i) => { if (b[key] == null) return; dd += (dd ? 'L' : 'M') + cx(i).toFixed(1) + ' ' + my(b[key]).toFixed(1) + ' '; });
            return dd ? `<path d="${dd}" fill="none" stroke="${col}" stroke-width="1"/>` : '';
        };
        parts.push(linePath('dif', '#2563eb'));
        parts.push(linePath('dea', '#f59e0b'));
        parts.push(`<text x="${plotL+2}" y="${mTop+9}" font-size="8" fill="#999">MACD</text>`);
        // 底仓/网格 区间带(左侧图例 + 段内简化文字)
        const BASE_COLOR = ['#b91c1c','#d97706','#d97706','#6b7280'];
        const BASE_TEXT  = ['重仓','半仓以下','半仓以下','清仓'];
        const GRID_COLOR = ['#16a34a','#16a34a','#16a34a','#9ca3af'];
        const GRID_TEXT  = ['启动','启动','启动','停用'];
        const ribbon = (y, colorArr, textArr, legend) => {
            let out = `<text x="2" y="${y+12.5}" font-size="9" fill="#555">${legend}</text>`;
            const segs = []; let sidx = 0;
            for (let i = 1; i <= n; i++) { if (i === n || series[i].cat !== series[sidx].cat) { segs.push([sidx, i-1, series[sidx].cat]); sidx = i; } }
            segs.forEach(([i0, i1, cat]) => {
                const x0 = plotL + i0 * slot, w = (i1 + 1 - i0) * slot;
                out += `<rect x="${x0.toFixed(1)}" y="${y}" width="${w.toFixed(1)}" height="${ribH}" fill="${colorArr[cat]}" opacity="0.92"/>`;
                if (w >= 30) out += `<text x="${(x0+w/2).toFixed(1)}" y="${y+12.5}" font-size="9" fill="#fff" text-anchor="middle">${textArr[cat]}</text>`;
            });
            return out;
        };
        parts.push(ribbon(ribTop, BASE_COLOR, BASE_TEXT, '底仓'));
        parts.push(ribbon(ribTop + ribH + 2, GRID_COLOR, GRID_TEXT, '网格'));
        return `<svg viewBox="0 0 ${W} ${H}" width="100%" xmlns="http://www.w3.org/2000/svg" style="display:block">${parts.join('')}</svg>`;
    }

    function hideAdviceTooltip() {
        clearAdviceHoverTimer();
        const tooltip = document.getElementById('adviceTooltip');
        if (tooltip) tooltip.style.display = 'none';
    }
    // ======================= MACD操盘建议Tooltip结束 =======================

    console.log("Adding event listeners and fetching initial data...");

    const gridDetailCloseBtn = document.getElementById('gridDetailCloseBtn');
    if (gridDetailCloseBtn) {
        gridDetailCloseBtn.addEventListener('click', hideGridDetailDialog);
    }
    const gridDetailDialog = document.getElementById('gridDetailDialog');
    if (gridDetailDialog) {
        gridDetailDialog.addEventListener('click', (event) => {
            if (event.target === gridDetailDialog) {
                hideGridDetailDialog();
            }
        });
    }

    // ⚠️ 新增: 加载风险模板
    loadRiskTemplates();

    fetchAllData(); // 脚本运行时加载初始数据

    // 暴露函数到全局作用域供HTML内联事件处理器使用
    window.applyRiskTemplate = applyRiskTemplate;
    window.showGridTooltip = showGridTooltip;
    window.hideGridTooltip = hideGridTooltip;
    window.showAdviceTooltip = showAdviceTooltip;
    window.hideAdviceTooltip = hideAdviceTooltip;
    window.normalizeStockCode = normalizeStockCode;
    window.previewStockNames = async function() {
        const textarea = document.getElementById('customStockInput');
        if (!textarea) return;
        const codes = textarea.value.split('\n')
            .map(s => s.trim())
            .filter(s => s.length > 0);
        if (codes.length === 0) return;

        // 从持仓数据构建名称映射
        let nameMap = {};
        try {
            const resp = await apiFetch('/api/positions-all');
            const data = await resp.json();
            if (data && data.status === 'success' && Array.isArray(data.data)) {
                data.data.forEach(p => {
                    const c = window.normalizeStockCode(p.stock_code);
                    if (c) nameMap[c] = p.stock_name || p.name || c;
                });
            }
        } catch (e) {
            console.warn('获取股票名称失败', e);
        }

        const area = document.getElementById('stockPreviewArea');
        const list = document.getElementById('stockPreviewList');
        if (!area || !list) return;
        area.classList.remove('hidden');

        list.innerHTML = codes.map(code => {
            const c = window.normalizeStockCode(code);
            const name = nameMap[c] || code;
            // 股票代码只允许 6 位数字；畸形输入降级为占位，
            // 确保拼进 onmouseenter 的 code 不可能注入（无需双重上下文转义）
            const safeCode = /^\d{6}$/.test(c) ? c : '------';
            return `<div class="flex items-center gap-2 px-2 py-1.5 bg-white rounded border text-sm">
                <span class="text-gray-400 text-xs font-mono">${escapeHtml(code)}</span>
                <span class="cursor-help font-medium text-blue-700" onmouseenter="showAdviceTooltip(event, '${safeCode}')" onmouseleave="hideAdviceTooltip()">${escapeHtml(name)}</span>
            </div>`;
        }).join('');
    };
    window.showGridDetailDialog = showGridDetailDialog;
});

console.log("Script loaded");
