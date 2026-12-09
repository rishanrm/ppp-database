var requestCount = 0
var initialFilterColumn = 'state'
var resetButtonClicked = false
var page = window.location.pathname.split('/')[1]
var $table = $('#table')
// Expanded details are presentation only and must not become CSV rows.
if ($.fn.bootstrapTable.defaults.exportOptions) {
    $.fn.bootstrapTable.defaults.exportOptions.onIgnoreRow = function ($row) {
        return $row.hasClass('detail-view');
    };
}
var $summaryTable = $('#summary-table')
var $resetButton = $('#resetButton')
var $summaryResetButton = $('#summaryResetButton')
var initialFilterValue = $table.attr('data-initial-state') || 'AK'
var colOptions = {}
var cdOptions = {}

if ($table.length) {
    fetch('/data/column_options.json')
        .then(function (response) {
            if (!response.ok) throw new Error('Lookup options request failed');
            return response.json();
        })
        .then(function (options) {
            colOptions = options;
            getOrderedData();
            updateCdOptions(initialFilterValue, '');
            $table.bootstrapTable();
        })
        .catch(function () {
            document.getElementById('lookup-error').hidden = false;
            document.querySelector('.pre-table-spinner-container').hidden = true;
        });
}

function updateCdOptions(state, cd) {
    var updatedOptionsHtml
    if (cd == '') {
        updatedOptionsHtml = '<option value selected="selected"></option>'
    } else {
        updatedOptionsHtml = '<option value></option>'
    }
    for (var [key, val] of Object.entries(colOptions.cd)) {
        if (key.includes(state)) {
            if (key == cd) {
                updatedOptionsHtml += '<option value="' + key + '" selected="selected">' + val + '</option>'
            } else {
                updatedOptionsHtml += '<option value="' + key + '">' + val + '</option>'
            }
        }
    }
    var cdColumn = document.getElementsByClassName('bootstrap-table-filter-control-cd')[0]
    if (cdColumn != undefined) {
        cdColumn.innerHTML = updatedOptionsHtml
    }
}

function ajaxRequest(params) {
    var actualInputValues = {};
    Object.keys(orderedData).forEach(function (column) {
        var value = $table.find('.bootstrap-table-filter-control-' + column).val();
        if (value) actualInputValues[column] = value;
    });

    if (requestCount === 0) {
        actualInputValues.state = initialFilterValue;
        $table.find('.bootstrap-table-filter-control-state').val(initialFilterValue);
        params.data.sort = 'loanamount';
        params.data.order = 'desc';
        params.data.offset = 0;
        $('button[name="toggle"]').contents().filter(function () {
            return this.nodeType === Node.TEXT_NODE;
        }).last().each(function () {
            if (this.data === ' Toggle') this.data = ' Show card view';
        });
    }
    updateCdOptions(actualInputValues.state, actualInputValues.cd || '');
    params.data.filter = JSON.stringify(actualInputValues);
    var searchValue = $('.loan-lookup .fixed-table-toolbar .search input').val();
    if (searchValue) params.data.search = searchValue;
    else delete params.data.search;

    requestCount++;
    $.get('/data/', Object.assign({page: page}, params.data))
        .then(function (res) {
            params.success(res)
            var thisTerm
            var loanTerm
            var stateSelected
            var loanCountTerm
            var loanTotal
            var jobsTotal
            var loanCount = res.total
            if (loanCount == 0) {
                summary = ' '
            } else {
                if (loanCount == 1) {
                    thisTerm = 'This'
                    loanCountTerm = ''
                    loanTerm = 'loan'
                } else {
                    thisTerm = 'These'
                    loanCountTerm = numberWithCommas(loanCount) + ' '
                    loanTerm = 'loans'
                }
                loanTotal = res.footer.loanamountsum
                if (loanTotal == null) {
                    loanTotal = '$ ¯\\_(ツ)_/¯'
                }
                jobsTotal = res.footer.jobsreportedsum
                var jobsString = ' job'

                if ((jobsTotal > 1) || (jobsTotal == null) || (jobsTotal == 0)) {
                    jobsString += 's'
                }
                if (jobsTotal == null) {
                    jobsTotal = '¯\\_(ツ)_/¯'
                }
                jobsTotal = numberWithCommas(jobsTotal)
                stateSelected = actualInputValues.state || ''
                var summary = ('<span class=\'summary-intro\'>THE GIST:</span> ' + thisTerm + ' <span class=\'summary-var\'>' + loanCountTerm + ' ' + stateSelected + ' ' + loanTerm + ' </span>received <span class=\'summary-var\'>' + loanTotal + '</span> in PPP funds and reported <span class=\'summary-var\'>' + jobsTotal + '</span> ' + jobsString + '.<span class="header-asterisk">*</span>')
            }
            var summaryDiv = document.getElementById("summary");
            summaryDiv.innerHTML = summary;
        }).fail(params.error);
}

function numberWithCommas(x) {
    return x.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

// <!-- Format loan amount data -->        
    function amountFormatter(value) {
        // return value.substring(0, value.length - 3)
        return value.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    }

    function naicsFormatter(value) {
        if (colOptions["naicscode"][value]) {
            return colOptions["naicscode"][value].replace(' ', '<br>');
        } else {
            return "Unanswered";
        }
    }

// <!-- Custom text for loading message, footer, search box placeholder, no match found -->
(function ($) {
    'use strict';
    $.fn.bootstrapTable.locales['en-US-custom'] = {
        formatLoadingMessage: function () {
            return 'Doing government work';
        },
        formatRecordsPerPage: function (pageNumber) {
            return pageNumber + ' results per page';
        },
        formatShowingRows: function (pageFrom, pageTo, totalRows) {
            return 'Showing ' + pageFrom.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",") + ' to ' + pageTo.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",") + ' of ' + totalRows.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",") + ' loans';
        },
        formatSearch: function () {
            return 'Search all columns';
        },
        formatNoMatches: function () {
            return '<br>Those loans don\'t exist...¯\\_(ツ)_/¯<br><br><br><br><br><br><br><br><br><br><br><br><br><br><br><br><br><br><br><br><br><br>';
        },
        formatExport: function () {
            return 'Export'
        },
    };
    $.extend($.fn.bootstrapTable.defaults, $.fn.bootstrapTable.locales['en-US-custom']);
})(jQuery);

// <!-- Format data when a row is expanded -->
var orderedData
function getOrderedData() {
    if(page.includes('all-data')) {
        orderedData = {
            "drawtype": "Draw Type",
            "fundingyear": "Funding Year",
            "loanamount": "Loan Amount",
            "businessname": "Business Name",
            "address": "Address",
            "city": "City",
            "state": "State",
            "zip": "ZIP Code",
            "naicscode": "Industry (NAICS Code)",
            "businesstype": "Business Type",
            "raceethnicity": "Race/Ethnicity",
            "gender": "Gender",
            "veteran": "Veteran",
            "nonprofit": "Nonprofit",
            "jobsreported": "Jobs Reported",
            "dateapproved": "Date Approved",
            "lender": "Lender",
            "cd": "House District"
        }
        if (!colOptions.drawtype || !colOptions.fundingyear) {
            delete orderedData.drawtype;
            delete orderedData.fundingyear;
        }
    } else if(page.includes('data-150k-and-up')) {
        orderedData = {
            "loanrange": "Loan Range",
            "businessname": "Business Name",
            "address": "Address",
            "city": "City",
            "state": "State",
            "zip": "ZIP Code",
            "naicscode": "Industry (NAICS Code)",
            "businesstype": "Business Type",
            "raceethnicity": "Race/Ethnicity",
            "gender": "Gender",
            "veteran": "Veteran",
            "nonprofit": "Nonprofit",
            "jobsreported": "Jobs Reported",
            "dateapproved": "Date Approved",
            "lender": "Lender",
            "cd": "House District"
        }
    } else if(page.includes('data-under-150k')) {
        orderedData = {
            "loanamount": "Loan Amount",
            "city": "City",
            "state": "State",                
            "zip": "ZIP Code",
            "naicscode": "Industry (NAICS Code)",
            "businesstype": "Business Type",
            "raceethnicity": "Race/Ethnicity",
            "gender": "Gender",
            "veteran": "Veteran",
            "nonprofit": "Nonprofit",
            "jobsreported": "Jobs Reported",
            "dateapproved": "Date Approved",
            "lender": "Lender",
            "cd": "House District"
        }
    }
}

function getOrderedColumns() {
    return Object.values(orderedData)
}

function reorderValues(row) {
    var orderedValues = []
    $.each(Object.keys(orderedData), function(index, value) {
        orderedValues.push(row[value])
    })
    return orderedValues
}

function formatValues(values) {
    var i;
    for (i = 0; i < values.length; i++) { 
        if (values[i] == null) {
            values[i] = "Unanswered"
        }
    }
    return values
}

function detailFormatter(index, row) {
    var orderedColumns = getOrderedColumns()
    var orderedValues = reorderValues(row)
    orderedValues = formatValues(orderedValues)
    var html = ['<div class="detailview">']
    var i = 0
    var value
    $.each(orderedColumns, function (index, columnName) {
        // if (columnName == "Loan Amount") {
        //     value = amountFormatter(orderedValues[i]);
        value = $('<span>').text(String(orderedValues[i])).html()

        // If NAICS code needs formatting:
        // if (columnName == "Industry (NAICS Code)") {
        //     value = colOptions["naicscode"][orderedValues[i]]
        // } else {
        //     value = orderedValues[i]
        // }
        html.push('<p><b>' + columnName + ':</b> ' + value + '</p>')
        i += 1
    })
    if (row.recordid) {
        $.each({recordid: 'Record ID', loannumber: 'SBA Loan Number', sourcefile: 'Source File', sourcerow: 'Source Row'}, function (field, label) {
            var sourceValue = row[field] == null || row[field] === '' ? 'Not supplied' : row[field]
            html.push('<p><b>' + label + ':</b> ' + $('<span>').text(String(sourceValue)).html() + '</p>')
        })
    }
    html.push('</div>')
    return html.join('')
}

function summaryDetailFormatter(index, row) {
    var summaryCols = {
        'state': 'State',
        'loancount': '# of Loans',
        'totaljobs': '# of Jobs',
        "totalloanamount": "Total $",
        "avgloansize": "Avg Loan $",
        "jobsperloan": "Avg Jobs / Loan",
        "dollarsperjob": "Avg $ / Job",
        "loancountnojobs": "# of Loans Reporting No Jobs",
        "totalloansnojobs": "Total $ for Loans Reporting No Jobs",
        "avgloansizenojobs": "Avg $ / Loan Reporting No Jobs"
    }
    var html = ['<div class="detailview">']
    $.each(row, function (key, value) {
        if (key == 'jobsperloan' || key == 'dollarsperjob') {
            html.push('<p><b>' + summaryCols[key] + '<span class="header-asterisk">*</span>' + ':</b> ' + value + '</p>')
        } else if (key == 'loancountnojobs' || key == 'totalloansnojobs' || key == 'avgloansizenojobs'){
            html.push('<p><b>' + summaryCols[key] + '<span class="header-asterisk">**</span>' + ':</b> ' + value + '</p>')
        } else {
            html.push('<p><b>' + summaryCols[key] + ':</b> ' + value + '</p>')
        }
    })
    html.push('</div>')
    return html.join('')
}

function sumFooterState() {
    return "ALL U.S."
}
function sumFooterLoanCount() {
    return "5,156,850"
}
function sumFooterTotalJobs() {
    return "50,785,196"
}
function sumFooterTotalAmount() {
    return "$522,949,800,494.12"
}
function sumFooterAvgLoan() {
    return "$101,408.77"
}
function sumFooterJobsPerLoan() {
    return "12.0"
}
function sumFooterDollarsPerJob() {
    return "$8,907.63"
}
function sumFooterLoanCountNullJobs() {
    return "932,556"
}
function sumFooterTotalAmountNullJobs() {
    return "$70,573,990,121.26"
}
function sumFooterAvgLoan() {
    return "$75,678.02"
}

function totalCurrencySort(a, b, rowA, rowB) {  
    a = +a.substring(1); // remove $
    b = +b.substring(1);
    if (a > b) return 1;
    if (a < b) return -1;
    return 0;
}

// <!-- Reset table button -->
$(function() {
    $resetButton.click(function () {
        requestCount = 0
        resetButtonClicked = true

        document.querySelector("[data-barba-namespace='data'] .outside .fixed-table-toolbar .search input").value = ''
        var columns = Object.keys(orderedData)
        for (column of columns) {
            $("#table").find("input.form-control.bootstrap-table-filter-control-" + column).val('')
            $('select[class*="bootstrap-table-filter-control-' + column + '"]').val('');
        }

        $('select[class*="bootstrap-table-filter-control-' + initialFilterColumn + '"]').val(initialFilterValue);
        $table.bootstrapTable('refresh')
    })
})

$(function() {
    $summaryResetButton.click(function () {
        $summaryTable.bootstrapTable('clearFilterControl')
    })
})

// <!-- Navigate back to Page 1 when the results per page selection changes -->
var currentPageSize = 10
var pageOneButton

$('#table').on('page-change.bs.table', function (pageSize, pageNumber) {
    selectedSize = document.querySelector("[data-barba-namespace='data'] .outside .fixed-table-pagination .page-size").textContent.trim();
    if (currentPageSize != selectedSize) {
        document.querySelector(".fixed-table-body").scrollTop = 0;
        currentPageSize = selectedSize;
        $("[aria-label='to page 1']").click();
    }
});

// <!-- Change Toggle View text -->
$('#table').on('toggle.bs.table', function (cardView) {
    var toggleText = $('button[name ="toggle"]').contents().filter(function() {
        return this.nodeType == Node.TEXT_NODE;
    })
    if (toggleText.prevObject[1].data === ' Hide card view') {
        toggleText.prevObject[1].data = ' Show table view'
    }
});

// <!-- Loading screen overlay -->
    var type = 'bsGrow'
    function loadingTemplate(message) {
        if (type === 'fa') {
            return '<i class="spinner-text" color:#007aff;font-size:32px;">Doing government work...&nbsp;&nbsp;</i><i style="color:#007aff;" class="fa fa-spinner fa-spin fa-fw fa-2x spinner-spinner"></i>'
        }
        if (type === 'pl') {
            return '<div class="ph-item"><div class="ph-picture"></div></div>'
        }
        if (type === 'bsGrow') {
            return '<i class="spinner-text text-primary";">Doing government work...&nbsp;&nbsp;</i><i class="spinner-grow text-primary spinner-spinner" role="status"><span class="sr-only">Loading...</span></i>'
        }
    }
    
// <!-- Fix for Toggle All issue where table overlaps bottom pagination controls -->
$('#table').on('post-body.bs.table', function (e, arg1, arg2) {
    $table.find('.detail-icon').attr('aria-label', 'Loan details');
    $table.closest('.fixed-table-body').attr({
        tabindex: '0',
        role: 'region',
        'aria-label': 'Loan results'
    });
    $table.bootstrapTable('resetView')

    if (resetButtonClicked) {
        document.querySelector("[data-barba-namespace='data'] .outside .fixed-table-toolbar .search input").value = ''
        var columns = Object.keys(orderedData)
        for (column of columns) {
            $("#table").find("input.form-control.bootstrap-table-filter-control-" + column).val('')
            $('select[class*="bootstrap-table-filter-control-' + column + '"]').val('');
        }
        $('select[class*="bootstrap-table-filter-control-' + initialFilterColumn + '"]').val(initialFilterValue);
        resetButtonClicked = false;
    }
});

var preBodyRanCount = 0
$('#table').on('pre-body.bs.table', function (e, arg1, arg2) {
    if (preBodyRanCount > 0) {
        $('div.hidden').fadeIn(500).removeClass('hidden');
    }
    preBodyRanCount++;
});

$('#summary-table').on('pre-body.bs.table', function (e, arg1, arg2) {
    if (preBodyRanCount > 0) {
        $('div.hidden').fadeIn(500).removeClass('hidden');
    }
    preBodyRanCount++;

    if (requestCount == 0) {
        // Customize toggle switch text
        var toggleText = $('button[name ="toggle"]').contents().filter(function() {
            return this.nodeType == Node.TEXT_NODE;
        })
        if (toggleText.prevObject[1].data === ' Toggle') {
            toggleText.prevObject[1].data = " Show card view"
        }
    }
});

// Sidebar menu closing fix
var checkbox = document.querySelector("input[id=openSidebarMenu]");
var div = document.createElement('div');
div.id = 'left-nav-cover';

function sidebarMenuClick(element, eventName) {
    if (typeof checkbox != null) {
        document.addEventListener('click', function (e) {
            e = e || window.event;
            var target = e.target || e.srcElement;
            if ((target.getAttribute("id") != "sidebarMenu" && target.getAttribute("id") != "openSidebarMenu") && document.getElementById("openSidebarMenu").checked == true) {
                document.getElementById("openSidebarMenu").checked = false;
                sidebarMenuClick(checkbox, 'change');
            };
            if (target.getAttribute("id") == "openSidebarMenu" && document.getElementById("openSidebarMenu").checked == false) {
                document.getElementById("openSidebarMenu").checked = false;
                sidebarMenuClick(checkbox, 'change');
            };
        }, false);

        document.getElementsByTagName('body')[0].appendChild(div);
        if (checkbox.checked) {
            div.innerHTML = "<div id='left-nav-cover-inner'></div>";
        } else {
            div.removeChild(document.getElementById("left-nav-cover-inner"));
        }
    }
}

// Cookie notification
if (localStorage.getItem('cookieSeen') != 'shown') {
    $('.cookie-box').delay(5000).fadeIn();
};

$('.cookie-close').click(function () {
    $('.cookie-box').fadeOut();
    localStorage.setItem('cookieSeen', 'shown')
})

// Hide initial page loader
$('#table').on('load-success.bs.table', function () {
    document.querySelector(".pre-table-spinner").style.display = "none";
});

// Scroll progress bar
$(window).scroll(function() {
    var scroll = $(window).scrollTop(),
    dh = $(document).height(),
    wh = $(window).height();
    scrollPercent = (scroll / (dh - wh)) * 100;
    $("#progressbar").css("height", scrollPercent + "%");
});

function summaryFormatterNumberOfLoans(data) {
    var field = this.field
    return '$' + data.map(function (row) {
    return +row[field].substring(1)
    }).reduce(function (sum, i) {
    return sum + i
    }, 0)
}

// Data column sorting (from BS-Table natural-sort JS)
function alphanum(a, b) {
    function chunkify(t) {
        var tz = [];
        var y = -1;
        var n = 0;

        for (var i = 0; i <= t.length; i++) {
        var _char = t.charAt(i);

        var charCode = _char.charCodeAt(0);

        var m = charCode === 46 || charCode >= 48 && charCode <= 57;

        if (m !== n) {
            tz[++y] = '';
            n = m;
        }

        tz[y] += _char;
        }

        return tz;
    }

    function stringfy(v) {
        if (typeof v === 'number') {
        v = "".concat(v);
        }

        if (!v) {
        v = '';
        }

        return v;
    }

    var aa = chunkify(stringfy(a));
    var bb = chunkify(stringfy(b));

    for (var x = 0; aa[x] && bb[x]; x++) {
        if (aa[x] !== bb[x]) {
        var c = Number(aa[x]);
        var d = Number(bb[x]);

        if (c === aa[x] && d === bb[x]) {
            return c - d;
        }

        return aa[x] > bb[x] ? 1 : -1;
        }
    }

    return aa.length - bb.length;
}

function numericOnly(a, b) {
    function stripNonNumber(s) {
        s = s.toString();
        s = s.replace(new RegExp(/[^0-9]/g), '');
        return parseInt(s, 10);
    }

    return stripNonNumber(a) - stripNonNumber(b);
}
