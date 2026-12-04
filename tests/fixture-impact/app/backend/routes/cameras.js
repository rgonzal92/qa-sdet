const express = require('express');
const service = require('../services/cameraService');

const router = express.Router();

router.get('/api/cameras', (req, res) => res.json(service.list()));
router.get('/api/cameras/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/cameras/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
