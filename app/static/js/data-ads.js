(function () {
    var layout = document.getElementById('data-layout');
    var banner = document.getElementById('data-ad');
    var rail = document.getElementById('data-rail');
    var railEligible = window.matchMedia('(min-width: 1280px)').matches;
    var bannerEligible = banner && window.matchMedia('(min-width: 320px)').matches;
    if (!bannerEligible && !railEligible) return;

    var side = 'right';
    if (railEligible) {
        try {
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
            if (bannerSlot) bannerSlot.defineSizeMapping(bannerMapping).addService(ads);
        }
        if (railEligible) {
            var unit = side === 'left' ? 'PPP_160x600_Alldata_Left' : 'PPP_160x600_Alldata_Right';
            var railMapping = gpt.sizeMapping()
                .addSize([1280, 0], [[160, 600]])
                .addSize([0, 0], [])
                .build();
            railSlot = gpt.defineSlot(network + unit, [160, 600], railId);
            if (railSlot) {
                railSlot.defineSizeMapping(railMapping).addService(ads);
                layout.classList.add('has-rail', 'rail-' + side);
            }
        }
        ads.addEventListener('slotRenderEnded', function (event) {
            if (event.slot === bannerSlot) banner.classList.toggle('has-ad', !event.isEmpty);
            if (event.slot === railSlot) {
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
