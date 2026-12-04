const express = require('express');
const service = require('../services/signMessageService');

const router = express.Router();

router.get('/api/messages', (req, res) => res.json(service.list()));
router.get('/api/messages/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/messages/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
