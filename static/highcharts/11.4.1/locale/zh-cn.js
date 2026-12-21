/* Highcharts 中文语言包（本地化版）
 * 用途：替代官方授权文件 locale/zh-cn.js 与旧插件 highcharts-zh_CN.js，
 *       内容基于 Highcharts 官方 lang 默认结构，功能等价且完全离线。
 * 依赖：需在 highstock.js / highcharts.js 之后加载。 */
(function (H) {
    if (!H || !H.setOptions) {
        return;
    }
    H.setOptions({
        lang: {
            // 日期时间
            months: ['一月', '二月', '三月', '四月', '五月', '六月', '七月', '八月', '九月', '十月', '十一月', '十二月'],
            monthsShort: ['1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月'],
            weekdays: ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'],
            weekdaysShort: ['周日', '周一', '周二', '周三', '周四', '周五', '周六'],
            now: '现在',
            back: '返回',
            prevWeek: '上一周',
            nextWeek: '下一周',
            moreThanExpected: '数值超出预期',
            lessThanExpected: '数值低于预期',
            // 工具栏 / 导出菜单
            zoom: '缩放',
            zoomIn: '放大',
            zoomOut: '缩小',
            printChart: '打印图表',
            resetZoom: '重置缩放比例',
            resetZoomTitle: '重置缩放比例为 1:1',
            contextButtonTitle: '图表导出菜单',
            viewData: '查看数据表格',
            exportData: '导出 CSV 文件',
            downloadJPEG: '下载 JPEG 图像',
            downloadPDF: '下载 PDF 文档',
            downloadPNG: '下载 PNG 图像',
            downloadSVG: '下载 SVG 矢量图像',
            downloadCSV: '下载 CSV 文件',
            downloadXLS: '下载 XLS 文件',
            exitFullscreen: '退出全屏',
            // 数字格式
            thousandsSep: ',',
            decimalPoint: '.',
            decimalDigits: -1,
            numericSymbolMagnitude: 1000,
            numericSymbols: ['千', '百万', '十亿', '万亿', '千万亿', '垓'],
            // 范围选择器
            rangeSelectorZoom: '缩放',
            rangeSelectorFrom: '从',
            rangeSelectorTo: '至',
            // 通用文案
            day: '天',
            week: '周',
            month: '月',
            year: '年',
            hour: '小时',
            minute: '分钟',
            second: '秒',
            loading: '载入中...',
            noData: '暂无数据',
            noAxis: '无数据',
            invalidDate: '无效日期'
        }
    });
}(window.Highcharts));
