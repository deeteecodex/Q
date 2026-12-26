import QtQuick

Item {
    id: root
    property real level: 0
    property real presence: 0
    property real thick: 18
    property real wavelen: 420
    property real gradspeed: 30
    property real spinOffset: 0
    property real waveSpeed: 0.4
    property color cRed: "#ff1919"
    property color cWhite: "#ffffff"
    property color cBlack: "#000000"
    property int bubbleSlots: 50
    property bool fxError: fx.status === ShaderEffect.Error
    property string fxLog: fx.log

    ShaderEffect {
        id: fx
        anchors.fill: parent
        property real time: 0
        property real level: root.level
        property real presence: root.presence
        property real phase: time * root.waveSpeed
        property real thick: root.thick
        property real wavelen: root.wavelen
        property real gradspeed: root.gradspeed
        property real spinOffset: root.spinOffset
        property vector2d resolution: Qt.vector2d(width, height)
        property color cRed: root.cRed
        property color cWhite: root.cWhite
        property color cBlack: root.cBlack
        fragmentShader: Qt.resolvedUrl("aurora.frag.qsb")
        NumberAnimation on time { from: 0; to: 100000; duration: 100000000; loops: Animation.Infinite }
    }

    Item {
        id: bubbleLayer
        anchors.fill: parent
        opacity: root.presence
        Repeater {
            id: rep
            model: root.bubbleSlots
            delegate: Rectangle {
                id: b
                property real vx: 0
                property real vy: 0
                property real life: 2
                property real xEnd: 0
                property real yEnd: 0
                visible: false
                opacity: 0
                antialiasing: true
                border.width: 1.3
                function start(x0, y0, vx_, vy_, r, life_, cr, cg, cb) {
                    anim.stop()
                    width = 2 * r
                    height = 2 * r
                    radius = r
                    color = Qt.rgba(cr, cg, cb, 60 / 255)
                    border.color = Qt.rgba(cr, cg, cb, 210 / 255)
                    x = x0 - r
                    y = y0 - r
                    xEnd = x + vx_ * life_
                    yEnd = y + vy_ * life_
                    vx = vx_
                    vy = vy_
                    life = life_
                    opacity = 0
                    visible = true
                    anim.restart()
                }
                function stop() {
                    anim.stop()
                    visible = false
                    opacity = 0
                }
                ParallelAnimation {
                    id: anim
                    NumberAnimation { target: b; property: "x"; to: b.xEnd; duration: b.life * 1000 }
                    NumberAnimation { target: b; property: "y"; to: b.yEnd; duration: b.life * 1000 }
                    SequentialAnimation {
                        NumberAnimation { target: b; property: "opacity"; from: 0; to: 1; duration: b.life * 500; easing.type: Easing.OutSine }
                        NumberAnimation { target: b; property: "opacity"; from: 1; to: 0; duration: b.life * 500; easing.type: Easing.InSine }
                    }
                    onFinished: b.visible = false
                }
            }
        }
    }

    Connections {
        target: bridge
        function onSpawnBubble(i, x, y, vx, vy, r, life, cr, cg, cb) {
            var item = rep.itemAt(i)
            if (item) item.start(x, y, vx, vy, r, life, cr, cg, cb)
        }
        function onClearBubbles() {
            for (var i = 0; i < rep.count; i++) {
                var item = rep.itemAt(i)
                if (item) item.stop()
            }
        }
    }
}
