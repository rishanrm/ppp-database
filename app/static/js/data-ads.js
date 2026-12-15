(function () {
    var layout = document.getElementById('data-layout');
    var banner = document.getElementById('data-ad');
    var rail = document.getElementById('data-rail');
    var railEligible = window.matchMedia('(min-width: 1280px)').matches;
    var bannerEligible = banner && window.matchMedia('(min-width: 320px)').matches;
    if (!bannerEligible && !railEligible) return;

    var page = location.pathname === '/summary-stats' ? 'summary' : 'lookup';
    var side = 'right';
    var variant = 'compact';
    if (railEligible) {
        try {
            // Keep the size experiment independent of left/right placement.
            if (window.matchMedia('(min-width: 1440px)').matches) {
                variant = sessionStorage.getItem('ppp-rail-test');
                if (variant !== 'wide' && variant !== 'control') {
                    variant = Math.random() < 0.5 ? 'wide' : 'control';
                    sessionStorage.setItem('ppp-rail-test', variant);
                }
            }
            var savedSide = sessionStorage.getItem('ppp-data-rail-placement');
            if (savedSide === 'left' || savedSide === 'right') {
                side = savedSide;
            } else {
                side = Math.random() < 0.5 ? 'left' : 'right';
                sessionStorage.setItem('ppp-data-rail-placement', side);
            }
        } catch (error) {
            // The ad can still load when the browser blocks session storage.
        }
    }

    var bannerId = 'div-gpt-ad-1708553407593-0';
    var railId = 'data-rail-slot';
    var network = '/101659253/';
    var gpt = window.googletag = window.googletag || {cmd: []};
    gpt.cmd.push(function () {
        var ads = gpt.pubads();
        var bannerSlot;
        var railSlot;
        if (bannerEligible) {
            var bannerMapping = gpt.sizeMapping()
                .addSize([970, 0], [[970, 90], [728, 90]])
                .addSize([728, 0], [[728, 90]])
                .addSize([320, 0], [[320, 100], [320, 50]])
                .addSize([0, 0], [])
                .build();
            bannerSlot = gpt.defineSlot(network + 'PPP_970x90_Alldata',
                [[970, 90], [728, 90], [320, 100], [320, 50]], bannerId);
            if (bannerSlot) {
                bannerSlot.setConfig({targeting: {ppp_slot: page + '_banner'}});
                bannerSlot.defineSizeMapping(bannerMapping).addService(ads);
            }
        }
        if (railEligible) {
            // The existing Ad Exchange line item targets this multi-size unit.
            var compact = [[160, 600], [120, 600]];
            var sizes = variant === 'wide' ? [[300, 600], [300, 250]].concat(compact) : compact;
            var railMapping = gpt.sizeMapping()
                .addSize([1440, 0], sizes)
                .addSize([1280, 0], compact)
                .addSize([0, 0], [])
                .build();
            railSlot = gpt.defineSlot(network + 'PPP_300x600_Alldata', sizes, railId);
            if (railSlot) {
                railSlot.setConfig({targeting: {ppp_slot: page + '_' + side + '_' + variant}});
                railSlot.defineSizeMapping(railMapping).addService(ads);
                layout.classList.toggle('wide-rail', variant === 'wide');
                layout.classList.add('has-rail', 'rail-' + side);
            }
        }
        ads.addEventListener('slotRenderEnded', function (event) {
            if (event.slot === bannerSlot) banner.classList.toggle('has-ad', !event.isEmpty);
            if (event.slot === railSlot) {
                // Match the winning creative and release unused table space.
                layout.classList.toggle('wide-rail', event.size ? event.size[0] === 300 : variant === 'wide');
                rail.classList.toggle('has-ad', !event.isEmpty);
                layout.classList.toggle('has-rail', !event.isEmpty);
            }
        });
        ads.enableSingleRequest();
        ads.collapseEmptyDivs();
        gpt.enableServices();
        if (bannerSlot) gpt.display(bannerId);
        if (railSlot) gpt.display(railId);
    });

    var script = document.createElement('script');
    script.async = true;
    script.src = 'https://securepubads.g.doubleclick.net/tag/js/gpt.js';
    document.head.appendChild(script);
})();
